# -*- coding: ascii -*-
"""
Inventario del proyecto (``scripts/inventario_proyecto.py``): lee, resume y compara
sin escribir dentro del proyecto ni ensenar nombres de ficheros de datos. Todo en
``tmp_path``.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from typing import Any, Dict

import pytest

GUION = Path(__file__).resolve().parents[2] / "scripts" / "inventario_proyecto.py"


def _cargar() -> Any:
    # Por ruta: un paquete ``scripts`` instalado en el entorno taparia al del proyecto.
    spec = importlib.util.spec_from_file_location("inventario_proyecto", GUION)
    assert spec is not None and spec.loader is not None
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


inventario = _cargar()


@pytest.fixture
def proyecto(tmp_path) -> Path:
    raiz = tmp_path / "proyecto"
    for ruta, texto in {
        "main.py": "print()", "src/a.py": "igual", "tests/test_a.py": "igual", "data/ear/juan.wav": "voz",
        "venv/lib/uno.py": "12345", "venv/lib/dos.py": "12345", "vacio.txt": "", "otro vacio.txt": "",
    }.items():
        fichero = raiz / ruta
        fichero.parent.mkdir(parents=True, exist_ok=True)
        fichero.write_text(texto, encoding="utf-8")
    return raiz


def _por_ruta(datos: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {entrada["ruta"]: entrada for entrada in datos["entradas"]}


@pytest.mark.parametrize("ruta, categoria", [
    ("venv/lib/x.py", "dependencia"), ("src/__pycache__/x.pyc", "cache"), ("logs/jarvis.log", "log"),
    ("src/x.bak", "temporal"), ("temp/x.png", "temporal"), ("salidas_windows/00.txt", "generado"),
    ("models/voz.onnx", "modelo"), ("data/knowledge/entities.json", "conocimiento"),
    ("data/memory/x.json", "dato_persistente"), ("config/config.json", "configuracion"), ("tests/a.py", "test"),
    ("src/a.py", "codigo"), ("main.py", "codigo"), ("docs/requirements/install.py", "herramienta"),
    ("cerrar_unidad.bat", "herramienta"), ("docs/readme/README.md", "documentacion"), ("LICENSE", "otro"),
])
def test_cada_ruta_tiene_su_categoria(ruta, categoria):
    assert inventario.clasificar(ruta) == categoria


def test_cada_fichero_lleva_sus_datos_y_una_dependencia_se_cuenta_entera(proyecto):
    entradas = _por_ruta(inventario.inventariar(proyecto))
    principal = entradas["main.py"]
    assert (principal["tipo"], principal["tamano"], len(principal["sha256"])) == ("fichero", 7, 64)
    assert (entradas["venv"]["tipo"], entradas["venv"]["ficheros"], entradas["venv"]["tamano"]) == ("agregado", 2, 10)
    assert not any(ruta.startswith("venv/") for ruta in entradas)


def test_un_enlace_no_se_sigue(proyecto, tmp_path):
    fuera = tmp_path / "fuera"
    fuera.mkdir()
    (fuera / "privado.txt").write_text("x", encoding="utf-8")
    try:
        os.symlink(fuera, proyecto / "enlace", target_is_directory=True)
    except OSError:
        pytest.skip("este equipo no permite crear enlaces")
    entradas = _por_ruta(inventario.inventariar(proyecto))
    assert entradas["enlace"]["tipo"] == "enlace"
    assert not any("privado" in ruta for ruta in entradas)


def test_lo_enorme_va_sin_hash_y_lo_ilegible_se_apunta(proyecto, monkeypatch):
    assert _por_ruta(inventario.inventariar(proyecto, limite_hash=4))["main.py"]["sha256"] is None

    def sin_permiso(_ruta: Path) -> str:
        raise PermissionError("denegado")

    monkeypatch.setattr(inventario, "_sha256", sin_permiso)
    datos = inventario.inventariar(proyecto)
    assert _por_ruta(datos)["main.py"]["sha256"] is None
    assert {"ruta": "main.py", "causa": "PermissionError"} in datos["no_inspeccionado"]


def test_resumen_y_duplicados(proyecto):
    resumen = inventario.resumir(inventario.inventariar(proyecto)["entradas"])
    assert resumen["por_categoria"]["dependencia"] == {"ficheros": 2, "bytes": 10}
    assert resumen["duplicados"] == [["src/a.py", "tests/test_a.py"]]  # los vacios no cuentan


def test_comparar_dos_inventarios(proyecto):
    antes = inventario.inventariar(proyecto)["entradas"]
    (proyecto / "src" / "a.py").write_text("otra cosa", encoding="utf-8")
    (proyecto / "vacio.txt").unlink()
    (proyecto / "nuevo.py").write_text("x", encoding="utf-8")
    assert inventario.comparar(antes, inventario.inventariar(proyecto)["entradas"]) == {
        "quitados": ["vacio.txt"], "anadidos": ["nuevo.py"], "cambiados": ["src/a.py"]}


def test_el_resumen_que_se_comparte_no_nombra_los_datos(proyecto):
    texto = inventario.texto_publico(inventario.inventariar(proyecto), {"cambiados": ["data/ear/juan.wav", "main.py"]})
    assert "juan" not in texto and str(proyecto) not in texto
    assert "data/ear/..." in texto and "  main.py" in texto


def test_no_escribe_dentro_del_proyecto(proyecto, tmp_path, capsys):
    antes = sorted(proyecto.rglob("*"))
    assert inventario.main(["--raiz", str(proyecto), "--salida", str(proyecto / "auditoria")]) == 2
    assert inventario.main(["--raiz", str(proyecto), "--salida", str(tmp_path / "fuera")]) == 0
    assert sorted(proyecto.rglob("*")) == antes
    guardado, = (tmp_path / "fuera").glob("inventario_*.json")
    datos = json.loads(guardado.read_text(encoding="utf-8"))
    assert datos["proyecto"] == "proyecto" and str(tmp_path) not in json.dumps(datos)

    capsys.readouterr()
    argumentos = ["--raiz", str(proyecto), "--salida", str(tmp_path / "otra")]
    assert inventario.main([*argumentos, "--comparar", str(guardado)]) == 0
    assert "== Cambiados: 0" in capsys.readouterr().out
    assert inventario.main([*argumentos, "--comparar", str(tmp_path / "no_existe.json")]) == 2
