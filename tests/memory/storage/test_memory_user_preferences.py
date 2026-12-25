# -*- coding: ascii -*-
"""
Preferencias de usuario: guardar, recuperar, aislar y no perder datos (5.4, 5.6).

``MemoryManager`` real sobre ``tmp_path``: una preferencia se guarda y se
recupera en la misma sesion y tras reiniciar; un usuario no ve las de otro
aunque su nombre sea el principio del otro; un fallo de escritura deja el
fichero anterior intacto y sin temporales; un fichero corrupto se copia aparte
antes de escribir; y un fallo observado no cuenta como uso.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from src.memory.storage import DEFAULT_USER_ID, MemoryManager

TIPO = "general"


def _fichero(memoria: MemoryManager) -> Path:
    return memoria.storage.base_path / "user_preferences.json"


@pytest.fixture
def memoria(tmp_path):
    return MemoryManager(tmp_path / "memoria")


# ---------------------------------------------------------------------------
# Guardar y recuperar
# ---------------------------------------------------------------------------


def test_sin_fichero_no_hay_preferencias_y_no_se_crea_nada(memoria):
    assert memoria.get_user_preferences(DEFAULT_USER_ID) == []
    assert memoria.get_user_preference(DEFAULT_USER_ID, TIPO, "idioma") is None
    assert not _fichero(memoria).exists()


def test_una_preferencia_se_guarda_y_se_recupera(memoria):
    assert memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "idioma", "es", {"origen": "voz"}) is True

    guardada = memoria.get_user_preference(DEFAULT_USER_ID, TIPO, "idioma")

    assert guardada is not None
    assert (guardada.preference_value, guardada.usage_count, guardada.context) == ("es", 1, {"origen": "voz"})


def test_actualizar_cambia_el_valor_y_cuenta_un_uso_mas(memoria):
    memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "idioma", "es")
    memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "idioma", "en")

    guardada = memoria.get_user_preference(DEFAULT_USER_ID, TIPO, "idioma")

    assert guardada is not None
    assert (guardada.preference_value, guardada.usage_count) == ("en", 2)
    assert len(memoria.get_user_preferences(DEFAULT_USER_ID)) == 1


def test_la_preferencia_se_conserva_tras_reiniciar(memoria):
    memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "navegador", "Google Chrome")

    reiniciada = MemoryManager(memoria.storage.base_path)
    guardada = reiniciada.get_user_preference(DEFAULT_USER_ID, TIPO, "navegador")

    assert guardada is not None
    assert guardada.preference_value == "Google Chrome"


# ---------------------------------------------------------------------------
# Aislamiento
# ---------------------------------------------------------------------------


def test_guardar_una_preferencia_no_altera_las_demas(memoria):
    memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "idioma", "es")
    memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "navegador", "Google Chrome")
    memoria.update_user_preference(DEFAULT_USER_ID, "voz", "velocidad", 1.2)

    idioma = memoria.get_user_preference(DEFAULT_USER_ID, TIPO, "idioma")

    assert idioma is not None
    assert (idioma.preference_value, idioma.usage_count) == ("es", 1)
    assert sorted(p.preference_key for p in memoria.get_user_preferences(DEFAULT_USER_ID, TIPO)) == ["idioma", "navegador"]
    assert len(memoria.get_user_preferences(DEFAULT_USER_ID)) == 3


def test_un_usuario_no_ve_las_preferencias_de_otro_con_nombre_parecido(memoria):
    # "default" es el principio de "default_user": antes las veia por el prefijo de la clave.
    memoria.update_user_preference("default_user", TIPO, "idioma", "es")
    memoria.update_user_preference("default", TIPO, "idioma", "en")

    assert [p.preference_value for p in memoria.get_user_preferences("default")] == ["en"]
    assert [p.preference_value for p in memoria.get_user_preferences("default_user")] == ["es"]
    assert memoria.get_user_preferences("defa") == []


# ---------------------------------------------------------------------------
# Escritura segura
# ---------------------------------------------------------------------------


def test_si_la_escritura_falla_queda_el_fichero_anterior_y_ningun_temporal(memoria):
    memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "idioma", "es")
    antes = _fichero(memoria).read_bytes()

    with patch("src.memory.storage.os.replace", side_effect=OSError("disco lleno")):
        guardado = memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "idioma", "en")

    assert guardado is False
    assert _fichero(memoria).read_bytes() == antes
    assert list(memoria.storage.base_path.glob("*.tmp")) == []
    # Lo que no llego al disco tampoco se sirve desde la cache.
    vigente = memoria.get_user_preference(DEFAULT_USER_ID, TIPO, "idioma")
    assert vigente is not None
    assert vigente.preference_value == "es"


def test_la_escritura_no_deja_temporales(memoria):
    memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "idioma", "es")

    assert sorted(p.name for p in memoria.storage.base_path.iterdir()) == ["user_preferences.json"]
    assert json.loads(_fichero(memoria).read_text(encoding="utf-8"))


def test_un_fichero_corrupto_se_copia_aparte_antes_de_escribir(memoria):
    original = b'{"default_user_general_idioma": {"user_id": "default_user", "preference_va'
    _fichero(memoria).write_bytes(original)

    assert memoria.get_user_preferences(DEFAULT_USER_ID) == []
    assert memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "navegador", "Google Chrome") is True

    copias = sorted(memoria.storage.base_path.glob("user_preferences.json.corrupto-*"))
    assert len(copias) == 1
    assert copias[0].read_bytes() == original
    guardado = json.loads(_fichero(memoria).read_text(encoding="utf-8"))
    assert list(guardado) == ["default_user_general_navegador"]


def test_si_no_se_puede_copiar_el_fichero_corrupto_no_se_escribe_encima(memoria):
    original = b"esto no es json"
    _fichero(memoria).write_bytes(original)

    with patch.object(MemoryManager, "_respaldar_fichero_corrupto", return_value=None):
        guardado = memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "idioma", "es")

    assert guardado is False
    assert _fichero(memoria).read_bytes() == original


def test_un_fichero_vacio_no_genera_copia(memoria):
    _fichero(memoria).write_bytes(b"")

    assert memoria.update_user_preference(DEFAULT_USER_ID, TIPO, "idioma", "es") is True
    assert list(memoria.storage.base_path.glob("*.corrupto-*")) == []


# ---------------------------------------------------------------------------
# Aprendizaje con resultado observado
# ---------------------------------------------------------------------------


def test_un_acierto_cuenta_un_uso_y_un_fallo_no(memoria):
    memoria.learn_user_preference(DEFAULT_USER_ID, "app_chrome", "resolution", True)
    memoria.learn_user_preference(DEFAULT_USER_ID, "app_chrome", "resolution", False)

    aprendida = memoria.get_user_preferences(DEFAULT_USER_ID, "entity_resolution")

    assert [(p.preference_value, p.usage_count) for p in aprendida] == [("app_chrome", 1)]
    assert aprendida[0].confidence == pytest.approx(0.5)


def test_un_primer_fallo_no_crea_una_preferencia_usable(memoria):
    memoria.learn_user_preference(DEFAULT_USER_ID, "app_edge", "resolution", False)

    aprendida = memoria.get_user_preferences(DEFAULT_USER_ID, "entity_resolution")

    assert [(p.preference_value, p.usage_count) for p in aprendida] == [("app_edge", 0)]
    assert aprendida[0].confidence == pytest.approx(0.3)


def test_aprender_no_toca_el_catalogo_de_entidades(memoria):
    for acierto in (True, True, False):
        memoria.learn_user_preference(DEFAULT_USER_ID, "app_chrome", "resolution", acierto)

    assert not (memoria.storage.base_path / "entities.json").exists()
