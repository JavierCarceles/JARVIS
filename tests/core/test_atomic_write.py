# -*- coding: ascii -*-
"""
Ficheros de datos seguros (``src/core/atomic_write.py``): ni quedan a medias, ni
pierden sus permisos, ni se guarda encima de uno que no se ha podido leer.

Lo que no se puede leer se decide en un solo sitio y aqui se comprueba en cada
almacen que lo usa, con el fallo que da Windows cuando un antivirus o la nube
tienen el fichero cogido.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

import pytest

from src.core import atomic_write
from src.core.atomic_write import set_aside_unreadable, write_text_atomic
from src.ear.learned_corrections import LearnedCorrections
from src.hands.planner.learning_system import MIN_COST_SAMPLES, LearningSystem
from src.memory.application_usage import ApplicationUsageProfile
from src.memory.conversation import ConversationMemory
from src.memory.prediction import EnhancedPredictionMemory


@pytest.mark.skipif(os.name != "posix", reason="Windows no tiene permiso de ejecucion")
def test_escribir_encima_conserva_los_permisos(tmp_path):
    lanzador = tmp_path / "abrir.command"
    lanzador.write_text("viejo", encoding="utf-8")
    lanzador.chmod(0o755)

    write_text_atomic(lanzador, "nuevo")

    assert lanzador.read_text(encoding="utf-8") == "nuevo"
    assert lanzador.stat().st_mode & 0o777 == 0o755


@pytest.mark.parametrize("bloqueos, se_guarda", [(2, True), (99, False)])
def test_un_bloqueo_de_un_instante_no_impide_guardar(tmp_path, monkeypatch, bloqueos, se_guarda):
    """En Windows, un antivirus que mira el fichero hace fallar el cambio de nombre."""
    ruta = tmp_path / "datos.json"
    ruta.write_text("viejo", encoding="utf-8")
    cambiar, fallos = os.replace, [0]

    def ocupado(origen: Any, destino: Any) -> None:
        fallos[0] += 1
        if fallos[0] <= bloqueos:
            raise PermissionError("en uso")
        cambiar(origen, destino)

    monkeypatch.setattr(os, "replace", ocupado)
    monkeypatch.setattr(atomic_write.time, "sleep", lambda _segundos: None)

    if se_guarda:
        write_text_atomic(ruta, "nuevo")
    else:
        with pytest.raises(PermissionError):
            write_text_atomic(ruta, "nuevo")

    assert [f.read_text(encoding="utf-8") for f in tmp_path.iterdir()] == ["nuevo" if se_guarda else "viejo"]


def test_un_fichero_estropeado_se_aparta_y_su_sitio_queda_libre(tmp_path):
    ruta = tmp_path / "datos.json"
    ruta.write_text("{ cortado", encoding="utf-8")

    assert set_aside_unreadable(ruta, ValueError("no es JSON")) is True

    assert not ruta.exists()
    assert [copia.read_text(encoding="utf-8") for copia in tmp_path.glob("datos.json.corrupto-*")] == ["{ cortado"]


def test_si_no_se_puede_apartar_no_se_puede_guardar_encima(tmp_path, monkeypatch):
    ruta = tmp_path / "datos.json"
    ruta.write_text("{ cortado", encoding="utf-8")

    def ocupado(origen: Any, destino: Any) -> None:
        raise PermissionError(f"{origen} en uso, no se renombra a {destino}")

    monkeypatch.setattr(os, "replace", ocupado)
    assert set_aside_unreadable(ruta, ValueError("no es JSON")) is False


# ---------------------------------------------------------------------------
# Un fallo pasajero de lectura no borra lo que hay
# ---------------------------------------------------------------------------


def _correcciones(ruta: Path) -> None:
    LearnedCorrections(ruta).record("espotifai", "Spotify")


def _costes(ruta: Path) -> None:
    sistema = LearningSystem(storage_path=ruta)
    for _ in range(MIN_COST_SAMPLES):
        sistema.record_action_execution("open_application", True, 1.0, 5.0, application="Paint")
    sistema.flush()


def _uso(ruta: Path) -> None:
    perfil = ApplicationUsageProfile(ruta)
    perfil.record_launch("paint")
    perfil.flush()


def _prediccion(ruta: Path) -> None:
    EnhancedPredictionMemory(str(ruta)).record_command("abrir_chrome")


ALMACENES = [_correcciones, _costes, _uso, _prediccion]


@pytest.fixture
def bloquear(monkeypatch) -> Callable[[Path], Any]:
    """Dentro del ``with``, leer ese fichero falla como si lo tuviera cogido otro programa."""
    abrir = open

    def contexto(ruta: Path) -> Any:
        parche = monkeypatch.context()

        def ocupado(fichero: Any, modo: str = "r", *resto: Any, **opciones: Any) -> Any:
            if Path(str(fichero)) == ruta and "r" in modo:
                raise PermissionError("lo tiene cogido otro programa")
            return abrir(fichero, modo, *resto, **opciones)

        class _Bloqueo:
            def __enter__(self) -> None:
                monkey = parche.__enter__()
                monkey.setattr("builtins.open", ocupado)
                monkey.setattr("io.open", ocupado)

            def __exit__(self, *motivo: Any) -> None:
                parche.__exit__(*motivo)

        return _Bloqueo()

    return contexto


@pytest.mark.parametrize("usar", ALMACENES)
def test_un_fichero_que_ahora_no_se_puede_leer_se_deja_como_esta(tmp_path, bloquear, usar):
    ruta = tmp_path / "datos.json"
    usar(ruta)
    guardado = ruta.read_bytes()

    with bloquear(ruta):
        usar(ruta)

    assert ruta.read_bytes() == guardado
    assert [fichero.name for fichero in tmp_path.iterdir()] == ["datos.json"]


@pytest.mark.parametrize("usar", ALMACENES)
def test_un_fichero_estropeado_se_aparta_y_se_sigue_guardando(tmp_path, usar):
    ruta = tmp_path / "datos.json"
    ruta.write_text("{ cortado", encoding="utf-8")

    usar(ruta)

    assert isinstance(json.loads(ruta.read_text(encoding="utf-8")), dict)
    assert len(list(tmp_path.glob("datos.json.corrupto-*"))) == 1


def test_los_aliases_y_el_historial_no_se_pisan_si_no_se_pudieron_leer(tmp_path, monkeypatch, bloquear):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ConversationMemory, "_static_alias_cache", None)
    datos = tmp_path / "data"
    datos.mkdir()
    aliases, historial = datos / "jarvis_learned_aliases.json", datos / "conversational_memory.json"
    aliases.write_text('{"pon musica": "abrir_spotify"}', encoding="utf-8")
    historial.write_text('[{"role": "user", "content": "hola", "timestamp": 1}]', encoding="utf-8")
    relativa = Path(ConversationMemory.FALLBACK_LEARNED_ALIASES_FILE)

    with bloquear(relativa):
        memoria = ConversationMemory()
    assert memoria.save_alias("abre el correo", "abrir_gmail") is False
    assert memoria.get_alias("abre el correo") == "abrir_gmail"  # vale para esta sesion
    assert json.loads(aliases.read_text(encoding="utf-8")) == {"pon musica": "abrir_spotify"}

    with bloquear(memoria._chat_history_path()):
        assert memoria.save_conversation("otra", "respuesta") is False
    assert memoria.save_conversation("otra", "respuesta") is True
    contenidos = [entrada["content"] for entrada in json.loads(historial.read_text(encoding="utf-8"))]
    assert contenidos == ["hola", "otra", "respuesta"]
