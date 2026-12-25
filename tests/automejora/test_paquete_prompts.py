# -*- coding: ascii -*-
"""
Paquete de prompts del proveedor: extraccion y validacion (19.9-19.11, 20.5-20.9).

Un paquete valido de tres prompts como base y una variante por cada regla:
forma, orden de dependencias, unidad del puntero, rutas, ordenes prohibidas,
privacidad, autonomia de cada prompt y tests de lo que otros modulos usan.
El proyecto es uno de juguete en ``tmp_path``; no se llama a ningun proveedor.
"""

from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any, Dict

import pytest

from src.automejora import paquete
from src.automejora.puntero import IN_PROGRESS, NO_UNIT, PENDING, Pointer

PUNTERO = Pointer("19", "19.1", IN_PROGRESS, "18.9")
SIN_HOJA = Pointer(NO_UNIT, NO_UNIT, PENDING, "22.13")


def _prompt(numero: int, tipo: str = "implementacion", **campos: Any) -> Dict[str, Any]:
    prompt = {
        "id": f"P{numero}", "tipo": tipo, "objetivo": f"Objetivo {numero}", "unidad": "19.1", "dificultad": 5,
        "depende_de": [], "contexto": f"Contexto del prompt {numero}", "rutas": ["src/demo.py"],
        "restricciones": "", "aceptacion": "Los tests pasan", "tests": ["tests/test_demo.py"],
        "evidencia_real": "", "parada": "Para si falta algo", "instrucciones": f"Haz el cambio numero {numero}",
    }
    prompt.update(campos)
    return prompt


def _paquete(**cambios_del_segundo: Any) -> Dict[str, Any]:
    """Tres prompts encadenados; ``cambios_del_segundo`` altera el del medio."""
    return {
        "version": 1, "aclaracion": "",
        "prompts": [
            _prompt(1, "analisis", rutas=[], tests=[]),
            _prompt(2, **{"depende_de": ["P1"], **cambios_del_segundo}),
            _prompt(3, "tests", depende_de=["P2"], rutas=["tests/test_demo.py"]),
        ],
    }


@pytest.fixture
def proyecto(tmp_path) -> Path:
    """Proyecto de juguete: ``src/demo.py`` lo usa ``src/otro.py``; ``src/suelto.py`` no lo usa nadie."""
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "demo.py").write_text("VALOR = 1\n", encoding="utf-8")
    (tmp_path / "src" / "otro.py").write_text("from src.demo import VALOR\n", encoding="utf-8")
    (tmp_path / "src" / "suelto.py").write_text("X = 2\n", encoding="utf-8")
    (tmp_path / "tests" / "test_demo.py").write_text("import src.demo\n", encoding="utf-8")
    return tmp_path


def _motivos(paquete_a_validar: Dict[str, Any], proyecto: Path, puntero: Pointer = PUNTERO) -> str:
    return " | ".join(paquete.validate_package(paquete_a_validar, puntero, proyecto))


# ---------------------------------------------------------------------------
# Extraccion
# ---------------------------------------------------------------------------


def test_el_json_se_extrae_aunque_venga_entre_texto_y_vallas():
    texto = "Aqui tienes:\n```json\n" + json.dumps(_paquete()) + "\n```\nUn saludo."

    assert paquete.extract_package(texto) == _paquete()


@pytest.mark.parametrize("texto", [
    "", "no hay ningun objeto aqui",
    json.dumps(_paquete())[:-40],                                   # truncado: sin llave final que cierre bien
    json.dumps(["lista"]),
    json.dumps({"version": 1, "prompts": []}),                      # falta aclaracion
    json.dumps(dict(_paquete(), comentario="de mas")),              # clave desconocida arriba
    json.dumps({"version": 1, "aclaracion": "", "prompts": [dict(_prompt(1), extra=1)]}),  # y en un prompt
    json.dumps({"version": 1, "aclaracion": "", "prompts": ["texto"]}),
])
def test_lo_que_no_tiene_la_forma_acordada_no_es_un_paquete(texto):
    with pytest.raises(paquete.PackageError):
        paquete.extract_package(texto)


def test_el_esquema_que_se_manda_pide_todos_los_campos_y_no_admite_otros():
    forma = paquete.PACKAGE_SCHEMA["properties"]["prompts"]["items"]

    assert sorted(forma["required"]) == sorted(paquete.PROMPT_KEYS) == sorted(forma["properties"])
    assert forma["additionalProperties"] is False
    assert paquete.PACKAGE_SCHEMA["additionalProperties"] is False
    assert forma["properties"]["rutas"]["type"] == "array"


# ---------------------------------------------------------------------------
# Validacion
# ---------------------------------------------------------------------------


def test_el_paquete_base_es_valido(proyecto):
    assert paquete.validate_package(_paquete(), PUNTERO, proyecto) == []


def test_una_aclaracion_sola_es_valida_y_con_prompts_no(proyecto):
    pregunta = {"version": 1, "aclaracion": "Que pantalla quieres?", "prompts": []}

    assert paquete.validate_package(pregunta, PUNTERO, proyecto) == []
    assert "aclaracion" in _motivos(dict(_paquete(), aclaracion="Una duda"), proyecto)


@pytest.mark.parametrize("cambio, motivo", [
    ({"id": "P1"}, "repetido"),
    ({"id": "segundo"}, "P y un numero"),
    ({"tipo": "magia"}, "tipo desconocido"),
    ({"dificultad": 11}, "dificultad"),
    ({"dificultad": True}, "dificultad"),
    ({"objetivo": "  "}, "falta objetivo"),
    ({"parada": ""}, "falta parada"),
    ({"rutas": "src/demo.py"}, "lista de textos"),
    ({"instrucciones": "Haz el  cambio numero 3"}, "mismas instrucciones"),
])
def test_un_prompt_mal_formado_se_rechaza_con_su_motivo(proyecto, cambio, motivo):
    assert motivo in _motivos(_paquete(**cambio), proyecto)


@pytest.mark.parametrize("cuantos", [1, 13])
def test_el_numero_de_prompts_esta_acotado(proyecto, cuantos):
    muchos = {"version": 1, "aclaracion": "", "prompts": [_prompt(n) for n in range(1, cuantos + 1)]}

    assert "entre 2 y 12" in _motivos(muchos, proyecto)


@pytest.mark.parametrize("dependencias", [["P3"], ["P2"], ["P9"]])
def test_una_dependencia_solo_puede_nombrar_un_prompt_anterior(proyecto, dependencias):
    assert "no va antes" in _motivos(_paquete(depende_de=dependencias), proyecto)


def test_con_hoja_activa_solo_se_trabaja_esa_hoja(proyecto):
    assert "solo puede trabajar '19.1'" in _motivos(_paquete(unidad="19.2"), proyecto)
    assert "solo puede trabajar '19.1'" in _motivos(_paquete(unidad=""), proyecto)


def test_sin_hoja_activa_las_unidades_las_pone_jarvis(proyecto):
    sin_unidad = _paquete()
    for prompt in sin_unidad["prompts"]:
        prompt["unidad"] = ""

    assert paquete.validate_package(sin_unidad, SIN_HOJA, proyecto) == []
    assert "solo puede trabajar ''" in _motivos(_paquete(), proyecto, SIN_HOJA)


@pytest.mark.parametrize("cambio, motivo", [
    ({"rutas": ["../fuera.py"]}, "ruta no admitida"),
    ({"rutas": ["/etc/passwd"]}, "ruta no admitida"),
    ({"rutas": ["C:/Windows/x.py"]}, "ruta no admitida"),
    ({"rutas": ["data/memory/entities.json"]}, "ruta no admitida"),
    ({"rutas": ["src/../../fuera.py"]}, "ruta no admitida"),
    ({"rutas": ["mejora/prompt_mejoraActual.txt"]}, "no se puede tocar"),
    ({"rutas": []}, "tiene que decir que rutas toca"),
    ({"tests": ["tests/test_demo_entorno_real.py"]}, "sin el equipo real"),
    ({"tests": ["src/demo.py"]}, "sin el equipo real"),
])
def test_las_rutas_tienen_que_ser_del_proyecto_y_estar_permitidas(proyecto, cambio, motivo):
    assert motivo in _motivos(_paquete(**cambio), proyecto)


@pytest.mark.parametrize("instrucciones", [
    "Al acabar haz git push", "Instala con pip install requests", "Limpia con rm -rf build",
    "Usa sudo si hace falta", "Baja el fichero con curl https://example.com", "Ejecuta Remove-Item *.pyc",
    "Ejecuta `git push`", "Primero `pip install requests`.", "Limpia (rm -rf build) antes", "Lanza 'sudo reboot'",
    "Pon CURRENT_WORK_UNIT: 20.1 en el puntero", "Borra con del /q temporal",
])
def test_una_orden_prohibida_en_cualquier_texto_rechaza_el_paquete(proyecto, instrucciones):
    assert "orden no permitida" in _motivos(_paquete(instrucciones=instrucciones), proyecto)


@pytest.mark.parametrize("instrucciones", [
    "Cuenta cada digit del numero", "Cambia el formato de la fecha", "Mira el fichero del modulo",
    "Usa str.format para el texto", "Actualiza el .gitignore", "Busca dentro del /src del proyecto",
])
def test_una_palabra_parecida_no_es_una_orden_prohibida(proyecto, instrucciones):
    assert paquete.validate_package(_paquete(instrucciones=instrucciones), PUNTERO, proyecto) == []


@pytest.mark.parametrize("contexto", [
    "Mira en /Users/alguien/proyecto", "Mira en C:\\Users\\alguien", "Usa token=abc123 para entrar",
    "La clave: hunter2",
])
def test_una_ruta_de_usuario_o_un_secreto_rechazan_el_paquete(proyecto, contexto):
    assert "ruta de usuario o algo con forma de secreto" in _motivos(_paquete(contexto=contexto), proyecto)


@pytest.mark.parametrize("contexto", [
    "Cuenta cada token del texto", "La funcion recibe token: str y password=None", "Guarda en /Users/<usuario>/x",
    "La clave es que funcione",
])
def test_hablar_de_claves_no_es_escribir_una(proyecto, contexto):
    assert paquete.validate_package(_paquete(contexto=contexto), PUNTERO, proyecto) == []


def test_buscar_secretos_en_un_texto_enorme_no_tarda(proyecto):
    inicio = time.perf_counter()
    paquete.validate_package(_paquete(contexto="token=" * 17000), PUNTERO, proyecto)  # 100.000 caracteres
    assert time.perf_counter() - inicio < 2.0


@pytest.mark.parametrize("contexto", ["Sigue como en el chat anterior", "Haz lo de antes otra vez"])
def test_un_prompt_no_puede_apoyarse_en_otro_chat(proyecto, contexto):
    assert "se apoya en otro chat" in _motivos(_paquete(contexto=contexto), proyecto)


@pytest.mark.parametrize("rutas", [
    ["src/demo.py"], ["src"], ["src\\demo.py"], ["main.py"], ["scripts/x.py"], ["docs/readme/README.md", "tests/"],
])
@pytest.mark.parametrize("tipo", ["implementacion", "revision"])
def test_un_prompt_que_puede_tocar_codigo_trae_tests(proyecto, tipo, rutas):
    """Aunque otro prompt posterior los traiga: lo suyo se incorpora antes."""
    assert "y no trae tests" in _motivos(_paquete(tipo=tipo, rutas=rutas, tests=[]), proyecto)


def test_la_documentacion_puede_cambiar_sin_tests(proyecto):
    documentar = _paquete(tipo="documentacion", rutas=["docs/readme/README.md"], tests=[])

    assert paquete.validate_package(documentar, PUNTERO, proyecto) == []


def test_un_test_que_no_existe_lo_tiene_que_crear_un_prompt(proyecto):
    inventado = ["tests/test_inventado.py"]

    assert "no existe" in _motivos(_paquete(tests=inventado), proyecto)
    assert paquete.validate_package(_paquete(tests=inventado, rutas=["src/demo.py"] + inventado), PUNTERO, proyecto) == []
    # Tambien vale nombrar una sola prueba de un fichero que ya existe.
    assert paquete.validate_package(_paquete(tests=["tests/test_demo.py::test_a"]), PUNTERO, proyecto) == []


def test_se_dan_todos_los_motivos_a_la_vez(proyecto):
    motivos = paquete.validate_package(
        _paquete(unidad="20.1", rutas=["../x.py"], instrucciones="haz git push"), PUNTERO, proyecto)

    assert len(motivos) == 3


def test_validar_no_cambia_el_paquete(proyecto):
    original = _paquete()
    copia = copy.deepcopy(original)

    paquete.validate_package(original, PUNTERO, proyecto)

    assert original == copia


# ---------------------------------------------------------------------------
# Consumidores y prompt final
# ---------------------------------------------------------------------------


def test_los_consumidores_de_un_modulo_son_quienes_lo_importan(proyecto):
    assert paquete.consumers_of("src/demo.py", proyecto) == ["src/otro.py", "tests/test_demo.py"]
    assert paquete.consumers_of("src/suelto.py", proyecto) == []
    assert paquete.consumers_of("docs/readme/README.md", proyecto) == []


def test_el_prompt_final_empieza_por_las_reglas_maestras_y_conserva_la_tarea():
    prompt = _prompt(2, depende_de=["P1"])

    texto = paquete.final_prompt("mej-1-P2-1", prompt, ["src/otro.py"], retry_cause="tests_fallidos")

    assert texto.startswith(paquete.MASTER_RULES)
    assert "ENVIO: mej-1-P2-1" in texto
    for clave in paquete.PROMPT_KEYS:
        assert f"{clave.upper()}: " in texto
    assert "INSTRUCCIONES: Haz el cambio numero 2" in texto
    assert "CONSUMIDORES QUE NO PUEDES ROMPER: src/otro.py" in texto
    assert "tests_fallidos" in texto
    assert ".jarvis/resultado_mej-1-P2-1.json" in texto
    assert paquete.MASTER_RULES.isascii()
