# -*- coding: ascii -*-
"""
El instalador en un equipo nuevo (22.3): que instala, que es imprescindible y que
dice cuando algo falla. No instala nada: ``pip``, ``venv`` y los subprocesos son
dobles. La comprobacion del equipo de verdad se pide con JARVIS_TEST_DESPLIEGUE_REAL=1.
"""

from __future__ import annotations

import ast
import importlib.util
import os
import re
import subprocess
import sys
import venv
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Set

import pytest

RAIZ = Path(__file__).resolve().parents[2]
CARPETA = RAIZ / "docs" / "requirements"
# Herramientas de linea de comandos o piezas que instalan otras: no se importan por su nombre.
SIN_IMPORT = {"pytest-cov", "black", "flake8", "pyobjc-core"}


@pytest.fixture
def instalador() -> Any:
    """El instalador recien cargado: sus listas de problemas y avisos, vacias."""
    spec = importlib.util.spec_from_file_location("install_jarvis", CARPETA / "install_jarvis.py")
    assert spec is not None and spec.loader is not None
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


# ---------------------------------------------------------------------------
# Que se instala y que es imprescindible
# ---------------------------------------------------------------------------


def test_cada_paquete_de_la_lista_se_comprueba_y_no_sobra_ninguno(instalador):
    pedidos = {re.split(r"[<>=!~; ]", linea, maxsplit=1)[0] for linea in instalador.leer_requirements()}
    comprobados = {*instalador.IMPORTS_COMUNES, *instalador.IMPORTS_WINDOWS, *instalador.IMPORTS_MAC}
    assert pedidos - SIN_IMPORT == comprobados


@pytest.mark.parametrize("windows, propio, ajeno", [(True, "pywin32", "pyobjc-core"), (False, "pyobjc-core", "pywin32")])
def test_cada_sistema_instala_solo_lo_suyo(instalador, monkeypatch, windows, propio, ajeno):
    monkeypatch.setattr(instalador, "IS_WINDOWS", windows)
    monkeypatch.setattr(instalador, "IS_MAC", not windows)
    suyos = [linea for linea in instalador.leer_requirements() if instalador.aplica_a_este_so(linea)]
    assert any(linea.startswith(propio) for linea in suyos)
    assert not any(linea.startswith(ajeno) for linea in suyos)
    assert any(linea.startswith("numpy") for linea in suyos)


def _sentencias(cuerpo: List[ast.stmt], windows: bool) -> Iterator[ast.stmt]:
    """Lo que siempre se ejecuta al importar: con la rama del sistema y sin lo que va en ``try``.

    El ``try`` de ``main.py`` que acaba en ``sys.exit`` tambien cuenta: si falla, JARVIS no arranca.
    """
    for nodo in cuerpo:
        if isinstance(nodo, ast.If) and "win32" in ast.dump(nodo.test):
            yield from _sentencias(nodo.body if windows else nodo.orelse, windows)
        elif isinstance(nodo, ast.Try) and any("'exit'" in ast.dump(linea) for h in nodo.handlers for linea in h.body):
            yield from _sentencias(nodo.body, windows)
        else:
            yield nodo


def _modulos(nodo: ast.stmt) -> List[str]:
    if isinstance(nodo, ast.Import):
        return [alias.name for alias in nodo.names]
    if isinstance(nodo, ast.ImportFrom) and nodo.module:
        return [nodo.module, *("%s.%s" % (nodo.module, alias.name) for alias in nodo.names)]
    return []


def _ficheros_de(modulo: str) -> Iterator[Path]:
    """Ficheros del proyecto que se ejecutan al importar ``modulo`` (con sus paquetes)."""
    partes = modulo.split(".")
    for hasta in range(1, len(partes) + 1):
        ruta = RAIZ.joinpath(*partes[:hasta])
        yield from (f for f in (ruta.with_suffix(".py"), ruta / "__init__.py") if f.is_file())


def _de_terceros_al_arrancar(windows: bool) -> Set[str]:
    pendientes, vistos, terceros = [RAIZ / "main.py"], set(), set()
    while pendientes:
        fichero = pendientes.pop()
        if fichero in vistos:
            continue
        vistos.add(fichero)
        for nodo in _sentencias(ast.parse(fichero.read_bytes()).body, windows):
            for modulo in _modulos(nodo):
                raiz = modulo.split(".")[0]
                if raiz == "src":
                    pendientes.extend(_ficheros_de(modulo))
                elif raiz not in sys.stdlib_module_names:
                    terceros.add(raiz)
    return terceros


@pytest.mark.parametrize("windows", [True, False])
def test_lo_imprescindible_es_lo_que_se_importa_al_arrancar(instalador, windows):
    """Un import nuevo sin condiciones en el arranque tiene que declararse imprescindible."""
    obligatorios = instalador.OBLIGATORIOS | (instalador.OBLIGATORIOS_WINDOWS if windows else set())
    assert {instalador.IMPORTS_COMUNES[paquete] for paquete in obligatorios} == _de_terceros_al_arrancar(windows)


def test_de_cada_paquete_opcional_se_dice_que_se_pierde(instalador):
    conocidos = {*instalador.IMPORTS_COMUNES, *instalador.IMPORTS_WINDOWS, *instalador.IMPORTS_MAC}
    assert set(instalador.PERDIDA) <= conocidos - instalador.OBLIGATORIOS


# ---------------------------------------------------------------------------
# Que hace y que dice cuando algo falla
# ---------------------------------------------------------------------------


def test_un_entorno_virtual_a_medias_se_rehace_entero(instalador, monkeypatch, tmp_path):
    entorno = tmp_path / ".venv"
    (entorno / "resto").mkdir(parents=True)
    creados: List[Dict[str, Any]] = []

    class Constructor:
        def __init__(self, **opciones: Any) -> None:
            self.opciones = opciones

        def create(self, ruta: Path) -> None:
            creados.append({"ruta": ruta, **self.opciones})

    monkeypatch.setattr(venv, "EnvBuilder", Constructor)
    monkeypatch.setattr(instalador, "VENV_DIR", entorno)
    monkeypatch.setattr(sys, "prefix", sys.base_prefix)
    monkeypatch.setattr(instalador.subprocess, "call", lambda orden, **_: 0)

    with pytest.raises(SystemExit) as salida:
        instalador.asegurar_venv(SimpleNamespace(venv=True), [])

    assert salida.value.code == 0
    assert creados == [{"ruta": entorno, "with_pip": True, "clear": True}]


def test_sin_lo_imprescindible_es_un_error_y_sin_lo_demas_un_aviso(instalador, monkeypatch):
    def ejecuta(orden: List[str], **_: Any) -> Any:
        falla = orden[-1] in ("import numpy", "import cv2", "import plotly")
        return SimpleNamespace(returncode=int(falla), stderr="ModuleNotFoundError: no esta\n" if falla else "")

    monkeypatch.setattr(instalador.subprocess, "run", ejecuta)
    instalador.verificar_imports()

    assert len(instalador.problemas) == 1 and "numpy" in instalador.problemas[0]
    assert [aviso.split(":")[0] for aviso in instalador.avisos] == ["Falta plotly", "Falta opencv-python"]
    assert instalador.SOLO_PRUEBAS in instalador.avisos[0]
    assert "te quedas sin reconocer botones" in instalador.avisos[1]


@pytest.mark.parametrize("problema, codigo", [("Falta numpy", 1), (None, 0)])
def test_solo_dice_como_arrancar_si_se_puede(instalador, monkeypatch, tmp_path, capsys, problema, codigo):
    monkeypatch.chdir(tmp_path)  # main() se va a la raiz del proyecto; al acabar se vuelve
    monkeypatch.setattr(sys, "argv", ["install_jarvis.py", "--sin-modelos"])
    for paso in ("comprobar_python", "asegurar_venv", "actualizar_pip", "instalar_torch", "instalar_requirements",
                 "verificar_imports", "comprobar_modelo_de_voz", "permisos_mac"):
        monkeypatch.setattr(instalador, paso, lambda *_: None)
    if problema:
        instalador.problemas.append(problema)

    try:
        instalador.main()
        salio = 0
    except SystemExit as exc:
        salio = exc.code

    assert salio == codigo
    assert ("Para arrancar JARVIS" in capsys.readouterr().out) is (codigo == 0)


def test_sin_git_lfs_se_avisa_de_que_no_habra_voz(instalador, monkeypatch, tmp_path):
    puntero = tmp_path / "model_fp16.onnx"
    puntero.write_bytes(b"version https://git-lfs.github.com/spec/v1\n")
    monkeypatch.setattr(instalador, "MODELO_DE_VOZ", puntero)
    monkeypatch.setattr(sys, "path", list(sys.path))
    instalador.comprobar_modelo_de_voz()
    assert "git lfs pull" in instalador.avisos[0]


@pytest.mark.parametrize("contenido, descarga, lanzados", [
    (b"version https://git-lfs.github.com/spec/v1\n", 0, ["-c", "-C"]),  # la baja y git no la ve como un cambio
    (b"version https://git-lfs.github.com/spec/v1\n", 1, ["-c"]),  # sin red: sigue el puntero, y se avisa despues
    (b"x" * 2_000_000, 0, []),  # ya estaba
], ids=["se descarga", "sin red", "ya estaba"])
def test_sin_git_lfs_el_modelo_de_voz_se_descarga(instalador, monkeypatch, tmp_path, contenido, descarga, lanzados):
    modelo = tmp_path / "model_fp16.onnx"
    modelo.write_bytes(contenido)
    ordenes: List[List[str]] = []
    monkeypatch.setattr(instalador, "MODELO_DE_VOZ", modelo)
    monkeypatch.setattr(instalador, "ejecutar", lambda orden: ordenes.append(orden) or descarga)
    monkeypatch.setattr(sys, "path", list(sys.path))

    instalador.descargar_modelo_de_voz()

    assert [orden[1] for orden in ordenes] == lanzados
    for orden in ordenes:
        assert str(modelo) in orden[-1] or repr(str(modelo)) in orden[-1]


@pytest.mark.parametrize("nombre", ["jarvis_requirements.bat", "jarvis_requirements.command", "install_jarvis.py"])
def test_el_instalador_no_lleva_rutas_de_un_equipo(nombre):
    texto = (CARPETA / nombre).read_text(encoding="utf-8")
    assert not any(ruta in texto for ruta in ("C:\\Users", "/Users/", "/home/", "Informatica"))


# ---------------------------------------------------------------------------
# En este equipo, de verdad
# ---------------------------------------------------------------------------


def test_las_dependencias_instaladas_encajan(instalador):
    if os.environ.get("JARVIS_TEST_DESPLIEGUE_REAL") != "1":
        pytest.skip("Establecer JARVIS_TEST_DESPLIEGUE_REAL=1 para comprobar las dependencias de este equipo")
    revision = subprocess.run([sys.executable, "-m", "pip", "check"], capture_output=True, text=True, timeout=120)
    print(revision.stdout)
    instalador.verificar_imports()
    assert instalador.problemas == []
    assert revision.returncode == 0, revision.stdout
