# -*- coding: ascii -*-
"""
El proyecto se sostiene leido, sin ejecutarlo (21.5, 21.6.1, 21.10.4, 21.17.2).

Solo se leen ficheros con ``ast``: vale igual en Windows y en macOS y ve un import
que apunta a un modulo retirado aunque nadie lo haya cargado todavia.
"""

from __future__ import annotations

import ast
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

RAIZ = Path(__file__).resolve().parents[2]
CARPETAS = ("src", "tests", "scripts", "docs/requirements")


@lru_cache(maxsize=1)
def _arboles() -> Tuple[Dict[str, ast.Module], List[str]]:
    """Arbol de cada ``.py`` del proyecto por su ruta relativa, y los que no se pueden leer."""
    ficheros = [RAIZ / "main.py"] + [f for carpeta in CARPETAS for f in sorted((RAIZ / carpeta).rglob("*.py"))]
    arboles, rotos = {}, []
    for fichero in ficheros:
        ruta = fichero.relative_to(RAIZ).as_posix()
        try:
            arboles[ruta] = ast.parse(fichero.read_bytes(), filename=ruta)  # bytes: alguno empieza con BOM
        except (SyntaxError, ValueError) as exc:
            rotos.append("%s: %s" % (ruta, exc))
    return arboles, rotos


def _imports(arbol: ast.Module) -> Iterator[Tuple[int, str, int]]:
    """Linea, modulo y nivel de cada import."""
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            yield from ((nodo.lineno, alias.name, 0) for alias in nodo.names)
        elif isinstance(nodo, ast.ImportFrom):
            yield nodo.lineno, nodo.module or "", nodo.level


def _existe(modulo: str) -> bool:
    ruta = RAIZ.joinpath(*modulo.split("."))
    return ruta.with_suffix(".py").is_file() or (ruta / "__init__.py").is_file() or (
        modulo.startswith("tests") and ruta.is_dir())


def test_todos_los_ficheros_python_se_pueden_leer():
    assert _arboles()[1] == []


def test_cada_import_del_proyecto_apunta_a_un_modulo_que_existe():
    perdidos = [
        "%s:%d %s" % (ruta, linea, modulo)
        for ruta, arbol in _arboles()[0].items() for linea, modulo, nivel in _imports(arbol)
        if nivel == 0 and modulo.split(".")[0] in ("src", "tests") and not _existe(modulo)
    ]
    assert perdidos == []


def test_src_no_usa_imports_relativos():
    assert ["%s:%d" % (ruta, linea) for ruta, arbol in _arboles()[0].items() if ruta.startswith("src/")
            for linea, _modulo, nivel in _imports(arbol) if nivel > 0] == []


def test_jarvis_no_depende_de_lo_experimental():
    assert ["%s:%d" % (ruta, linea) for ruta, arbol in _arboles()[0].items()
            if ruta == "main.py" or (ruta.startswith("src/") and not ruta.startswith("src/experimental/"))
            for linea, modulo, _nivel in _imports(arbol) if modulo.startswith("src.experimental")] == []


def _definidos(arbol: ast.Module) -> set:
    nombres = set()
    for nodo in arbol.body:
        if isinstance(nodo, (ast.ClassDef, ast.FunctionDef)):
            nombres.add(nodo.name)
        elif isinstance(nodo, (ast.Assign, ast.AnnAssign)):
            destinos = nodo.targets if isinstance(nodo, ast.Assign) else [nodo.target]
            nombres.update(destino.id for destino in destinos if isinstance(destino, ast.Name))
    return nombres


def test_lo_que_el_planificador_exporta_bajo_demanda_existe():
    """``src.hands.planner`` carga por nombre: un nombre mal escrito solo fallaria al usarlo."""
    arboles = _arboles()[0]
    tabla = next(
        ast.literal_eval(nodo.value) for nodo in arboles["src/hands/planner/__init__.py"].body
        if isinstance(nodo, (ast.Assign, ast.AnnAssign)) and nodo.value is not None
        and "_LAZY_EXPORTS" in ast.dump(nodo.targets[0] if isinstance(nodo, ast.Assign) else nodo.target))
    assert tabla
    perdidos = [
        nombre for nombre, (modulo, atributo) in tabla.items()
        if atributo not in _definidos(arboles.get("src/hands/planner/%s.py" % modulo.lstrip("."), ast.Module([], [])))
    ]
    assert perdidos == []


def test_no_hay_dos_ficheros_de_prueba_con_el_mismo_nombre():
    """Sin ``__init__.py`` en las carpetas, pytest no puede cargar dos ficheros que se llamen igual."""
    veces = Counter(Path(ruta).name for ruta in _arboles()[0] if Path(ruta).name.startswith("test_"))
    assert [nombre for nombre, n in veces.items() if n > 1] == []
