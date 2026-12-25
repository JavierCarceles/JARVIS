# -*- coding: ascii -*-
"""
Copia aislada del proyecto, cambios por huella, incorporacion con respaldo y reversion (19.12, 19.13, 20.10).

Solo ficheros en ``tmp_path``: la copia no trae datos ni caches, un cambio en
la copia no toca el proyecto hasta que se incorpora, todo se puede deshacer
y una incorporacion que falla a mitad deja el proyecto como estaba. Nada se
escribe fuera de ``tmp_path``.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Tuple

import pytest

from src.automejora import workspace
from src.automejora.workspace import Changes


@pytest.fixture
def proyecto(tmp_path) -> Path:
    raiz = tmp_path / "proyecto"
    for carpeta in ("src", "tests", "docs/requirements", "mejora", "data/knowledge", "src/__pycache__", ".git"):
        (raiz / carpeta).mkdir(parents=True)
    (raiz / "main.py").write_text("print('hola')\n", encoding="utf-8")
    (raiz / "src" / "demo.py").write_text("VALOR = 1\n", encoding="utf-8")
    (raiz / "src" / "otro.py").write_text("OTRO = 2\n", encoding="utf-8")
    (raiz / "src" / "__pycache__" / "demo.pyc").write_bytes(b"\x00cache")
    (raiz / "tests" / "test_demo.py").write_text("def test_a():\n    assert True\n", encoding="utf-8")
    (raiz / "docs" / "requirements" / "requirements.txt").write_text("requests\n", encoding="utf-8")
    (raiz / "mejora" / "prompt_mejoraActual.txt").write_text("CURRENT_PHASE: 1\n", encoding="utf-8")
    (raiz / "data" / "personal.json").write_text("{}", encoding="utf-8")
    (raiz / "data" / "knowledge" / "capabilities.json").write_text("{}", encoding="utf-8")
    # Restos que dejan el sistema y una escritura cortada: ni se copian ni son cambios.
    (raiz / "src" / ".DS_Store").write_bytes(b"\x00")
    (raiz / "src" / ".tmp_a1b2.py").write_text("A MEDIAS", encoding="utf-8")
    (raiz / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    return raiz


@pytest.fixture
def copia(tmp_path, proyecto) -> Path:
    return workspace.create_workspace(proyecto, tmp_path / "copia")


def _cambiar(copia: Path) -> Tuple[Any, Changes]:
    """Modifica un fichero y crea otro en la copia; devuelve la huella de antes y los cambios."""
    antes = workspace.manifest(copia)
    (copia / "src" / "demo.py").write_text("VALOR = 2\n", encoding="utf-8")
    (copia / "src" / "nuevo.py").write_text("NUEVO = 3\n", encoding="utf-8")
    return antes, workspace.diff(antes, workspace.manifest(copia))


# ---------------------------------------------------------------------------
# La copia y las huellas
# ---------------------------------------------------------------------------


def test_la_copia_trae_el_codigo_y_no_los_datos_ni_las_caches(copia):
    assert (copia / "src" / "demo.py").is_file()
    assert (copia / "main.py").is_file()
    assert (copia / "mejora" / "prompt_mejoraActual.txt").is_file()
    # Lo unico de data/ es el conocimiento publico: sin el, la suite no arranca en la copia.
    assert (copia / "data" / "knowledge" / "capabilities.json").is_file()
    for ausente in ("data/personal.json", ".git", "src/__pycache__", "src/.DS_Store", "src/.tmp_a1b2.py"):
        assert not (copia / ausente).exists()


def test_la_copia_no_se_crea_encima_de_otra(proyecto, copia):
    with pytest.raises(FileExistsError):
        workspace.create_workspace(proyecto, copia)


def test_la_huella_del_proyecto_y_la_de_su_copia_son_iguales(proyecto, copia):
    huella = workspace.manifest(proyecto)

    assert huella == workspace.manifest(copia)
    assert sorted(huella) == [
        "docs/requirements/requirements.txt", "main.py", "mejora/prompt_mejoraActual.txt",
        "src/demo.py", "src/otro.py", "tests/test_demo.py",
    ]


def test_los_cambios_salen_de_comparar_huellas(copia):
    antes, cambios = _cambiar(copia)
    (copia / "src" / "otro.py").unlink()

    cambios = workspace.diff(antes, workspace.manifest(copia))

    assert (cambios.created, cambios.modified, cambios.deleted) == (("src/nuevo.py",), ("src/demo.py",), ("src/otro.py",))
    assert cambios.written == ("src/nuevo.py", "src/demo.py")
    assert workspace.diff(antes, antes) == Changes()


# ---------------------------------------------------------------------------
# Incorporar y deshacer
# ---------------------------------------------------------------------------


def test_un_cambio_en_la_copia_no_toca_el_proyecto_hasta_que_se_incorpora(proyecto, copia, tmp_path):
    inicial = workspace.manifest(proyecto)
    _, cambios = _cambiar(copia)
    assert workspace.manifest(proyecto) == inicial

    hechos = workspace.incorporate(copia, proyecto, cambios, tmp_path / "respaldo")

    assert hechos == ["src/nuevo.py", "src/demo.py"]
    final = workspace.manifest(proyecto)
    assert (proyecto / "src" / "demo.py").read_text(encoding="utf-8") == "VALOR = 2\n"
    assert {ruta for ruta in final if final[ruta] != inicial.get(ruta)} == {"src/demo.py", "src/nuevo.py"}
    assert (tmp_path / "respaldo" / "ficheros" / "src" / "demo.py").read_text(encoding="utf-8") == "VALOR = 1\n"


def test_deshacer_devuelve_el_proyecto_a_como_estaba(proyecto, copia, tmp_path):
    inicial = workspace.manifest(proyecto)
    _, cambios = _cambiar(copia)
    workspace.incorporate(copia, proyecto, cambios, tmp_path / "respaldo")

    pendientes = workspace.revert(proyecto, tmp_path / "respaldo")

    assert pendientes == []
    assert workspace.manifest(proyecto) == inicial


def test_un_fichero_creado_que_el_usuario_cambio_despues_no_se_borra_al_deshacer(proyecto, copia, tmp_path):
    _, cambios = _cambiar(copia)
    workspace.incorporate(copia, proyecto, cambios, tmp_path / "respaldo")
    (proyecto / "src" / "nuevo.py").write_text("NUEVO = 'lo he tocado yo'\n", encoding="utf-8")

    pendientes = workspace.revert(proyecto, tmp_path / "respaldo")

    assert pendientes == ["src/nuevo.py"]
    assert (proyecto / "src" / "nuevo.py").read_text(encoding="utf-8") == "NUEVO = 'lo he tocado yo'\n"
    assert (proyecto / "src" / "demo.py").read_text(encoding="utf-8") == "VALOR = 1\n"


def test_un_fichero_modificado_que_el_usuario_cambio_despues_no_se_pisa_al_deshacer(proyecto, copia, tmp_path):
    _, cambios = _cambiar(copia)
    workspace.incorporate(copia, proyecto, cambios, tmp_path / "respaldo")
    (proyecto / "src" / "demo.py").write_text("VALOR = 'lo he tocado yo'\n", encoding="utf-8")

    pendientes = workspace.revert(proyecto, tmp_path / "respaldo")

    assert pendientes == ["src/demo.py"]
    assert (proyecto / "src" / "demo.py").read_text(encoding="utf-8") == "VALOR = 'lo he tocado yo'\n"
    assert not (proyecto / "src" / "nuevo.py").exists()


def test_con_todo_deshecho_repetirlo_ya_no_toca_nada(proyecto, copia, tmp_path):
    _, cambios = _cambiar(copia)
    workspace.incorporate(copia, proyecto, cambios, tmp_path / "respaldo")
    assert workspace.revert(proyecto, tmp_path / "respaldo") == []
    (proyecto / "src" / "nuevo.py").write_text("NUEVO = 3\n", encoding="utf-8")  # igual que el que se deshizo

    assert workspace.revert(proyecto, tmp_path / "respaldo") == []

    assert (proyecto / "src" / "nuevo.py").is_file()


def test_un_fichero_que_no_se_puede_devolver_no_impide_deshacer_los_demas(proyecto, copia, tmp_path, monkeypatch):
    inicial = workspace.manifest(proyecto)
    antes = workspace.manifest(copia)
    for nombre in ("demo.py", "otro.py"):
        (copia / "src" / nombre).write_text("CAMBIADO = 1\n", encoding="utf-8")
    workspace.incorporate(copia, proyecto, workspace.diff(antes, workspace.manifest(copia)), tmp_path / "respaldo")
    escribir = workspace.write_bytes_atomic

    def otro_esta_abierto(destino: Path, datos: bytes) -> int:
        if destino.name == "otro.py":
            raise PermissionError("lo tiene abierto otro programa")
        return escribir(destino, datos)

    with monkeypatch.context() as parche:
        parche.setattr(workspace, "write_bytes_atomic", otro_esta_abierto)
        assert workspace.revert(proyecto, tmp_path / "respaldo") == ["src/otro.py"]

    assert (proyecto / "src" / "demo.py").read_text(encoding="utf-8") == "VALOR = 1\n"
    # En cuanto se puede, se termina de deshacer.
    assert workspace.revert(proyecto, tmp_path / "respaldo") == []
    assert workspace.manifest(proyecto) == inicial


def test_cambiar_solo_las_mayusculas_de_un_nombre_no_pierde_el_fichero(proyecto, copia, tmp_path):
    """En Windows y macOS ``otro.py`` y ``Otro.py`` son el mismo fichero."""
    antes = workspace.manifest(copia)
    (copia / "src" / "otro.py").rename(copia / "src" / "Otro.py")
    cambios = workspace.diff(antes, workspace.manifest(copia))
    assert (cambios.created, cambios.deleted) == (("src/Otro.py",), ("src/otro.py",))

    def nombres() -> list:
        return [ruta.name for ruta in (proyecto / "src").iterdir() if ruta.name.lower() == "otro.py"]

    workspace.incorporate(copia, proyecto, cambios, tmp_path / "respaldo", delete=True)
    assert nombres() == ["Otro.py"]
    assert (proyecto / "src" / "Otro.py").read_text(encoding="utf-8") == "OTRO = 2\n"

    assert workspace.revert(proyecto, tmp_path / "respaldo") == []
    assert nombres() == ["otro.py"]


@pytest.mark.skipif(os.name != "posix", reason="Windows no tiene permiso de ejecucion")
def test_un_lanzador_se_sigue_pudiendo_abrir_despues_de_incorporarlo_y_de_deshacerlo(proyecto, tmp_path):
    lanzador = proyecto / "docs" / "requirements" / "arrancar.command"
    lanzador.write_text("#!/bin/sh\n", encoding="utf-8")
    lanzador.chmod(0o755)
    copia = workspace.create_workspace(proyecto, tmp_path / "otra_copia")
    antes = workspace.manifest(copia)
    (copia / "docs" / "requirements" / "arrancar.command").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

    workspace.incorporate(copia, proyecto, workspace.diff(antes, workspace.manifest(copia)), tmp_path / "respaldo")
    assert lanzador.stat().st_mode & 0o777 == 0o755

    workspace.revert(proyecto, tmp_path / "respaldo")
    assert lanzador.read_text(encoding="utf-8") == "#!/bin/sh\n"
    assert lanzador.stat().st_mode & 0o777 == 0o755


def test_los_borrados_solo_se_aplican_si_se_pide_y_se_pueden_deshacer(proyecto, copia, tmp_path):
    antes = workspace.manifest(copia)
    (copia / "src" / "otro.py").unlink()
    cambios = workspace.diff(antes, workspace.manifest(copia))

    assert workspace.incorporate(copia, proyecto, cambios, tmp_path / "sin_borrar") == []
    assert (proyecto / "src" / "otro.py").is_file()

    assert workspace.incorporate(copia, proyecto, cambios, tmp_path / "respaldo", delete=True) == ["src/otro.py"]
    assert not (proyecto / "src" / "otro.py").exists()
    assert workspace.revert(proyecto, tmp_path / "respaldo") == []
    assert (proyecto / "src" / "otro.py").read_text(encoding="utf-8") == "OTRO = 2\n"


def test_una_incorporacion_que_falla_a_mitad_deja_el_proyecto_como_estaba(proyecto, copia, tmp_path, monkeypatch):
    inicial = workspace.manifest(proyecto)
    _, cambios = _cambiar(copia)
    escribir = workspace.write_bytes_atomic
    llamadas = []

    def falla_en_el_segundo(destino: Path, datos: bytes) -> int:
        llamadas.append(destino.name)
        if len(llamadas) == 2:
            raise OSError("disco lleno")
        return escribir(destino, datos)

    monkeypatch.setattr(workspace, "write_bytes_atomic", falla_en_el_segundo)

    with pytest.raises(OSError, match="disco lleno"):
        workspace.incorporate(copia, proyecto, cambios, tmp_path / "respaldo")

    assert workspace.manifest(proyecto) == inicial


def test_repetir_la_incorporacion_sobre_el_mismo_respaldo_no_cambia_nada(proyecto, copia, tmp_path):
    inicial = workspace.manifest(proyecto)
    _, cambios = _cambiar(copia)
    workspace.incorporate(copia, proyecto, cambios, tmp_path / "respaldo")
    tras_una = workspace.manifest(proyecto)

    workspace.incorporate(copia, proyecto, cambios, tmp_path / "respaldo")

    assert workspace.manifest(proyecto) == tras_una
    assert workspace.revert(proyecto, tmp_path / "respaldo") == []
    assert workspace.manifest(proyecto) == inicial  # el respaldo sigue siendo el del primer estado


def test_sustituir_un_fichero_de_estado_guarda_copia_y_comprueba_lo_escrito(proyecto, tmp_path):
    puntero = proyecto / "mejora" / "prompt_mejoraActual.txt"

    workspace.replace_verified(puntero, "CURRENT_PHASE: 2\n", tmp_path / "respaldo")

    assert puntero.read_text(encoding="utf-8") == "CURRENT_PHASE: 2\n"
    assert (tmp_path / "respaldo" / puntero.name).read_text(encoding="utf-8") == "CURRENT_PHASE: 1\n"


def test_si_lo_escrito_no_es_lo_que_se_pidio_se_restaura_la_copia(proyecto, tmp_path, monkeypatch):
    puntero = proyecto / "mejora" / "prompt_mejoraActual.txt"
    monkeypatch.setattr(workspace, "write_text_atomic", lambda destino, texto: destino.write_text("ROTO", encoding="utf-8"))

    with pytest.raises(RuntimeError, match="no quedo como se escribio"):
        workspace.replace_verified(puntero, "CURRENT_PHASE: 2\n", tmp_path / "respaldo")

    assert puntero.read_text(encoding="utf-8") == "CURRENT_PHASE: 1\n"


def test_un_py_roto_se_detecta_sin_ejecutarlo(copia):
    (copia / "src" / "demo.py").write_text("def roto(:\n", encoding="utf-8")
    (copia / "src" / "marca.py").write_text("raise SystemExit('no se ejecuta')\n", encoding="utf-8")

    errores = workspace.syntax_errors(copia, ["src/demo.py", "src/marca.py", "docs/requirements/requirements.txt"])

    assert len(errores) == 1
    assert errores[0].startswith("src/demo.py: ")


def test_un_py_con_marca_de_utf8_es_valido(copia):
    """Asi escribe PowerShell, y Python lo admite."""
    (copia / "src" / "demo.py").write_bytes(b"\xef\xbb\xbfVALOR = 2\n")

    assert workspace.syntax_errors(copia, ["src/demo.py"]) == []


def test_la_copia_y_el_proyecto_se_comparan_sin_el_estado_de_trabajo(proyecto, copia):
    (proyecto / "mejora" / "prompt_mejoraActual.txt").write_text("CURRENT_PHASE: 2\n", encoding="utf-8")
    assert workspace.same_code(copia, proyecto) is True

    (proyecto / "src" / "demo.py").write_text("VALOR = 9\n", encoding="utf-8")
    assert workspace.same_code(copia, proyecto) is False
    assert workspace.same_code(copia.with_name("no_existe"), proyecto) is False


def test_solo_se_borra_una_copia_de_trabajo_propia(tmp_path, monkeypatch):
    temporal = tmp_path / "temporal"
    temporal.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporal))  # la "carpeta temporal del sistema" de este test
    ajena = tmp_path / "jarvis_mejora_falsa"  # con el nombre correcto, pero fuera de la carpeta temporal
    otra = temporal / "otra_carpeta"          # dentro de ella, pero no es una copia de trabajo
    propia = workspace.free_workspace_path("prueba")
    for carpeta in (ajena, otra, propia):
        carpeta.mkdir()
    (propia / "fichero.txt").write_text("x", encoding="utf-8")

    for carpeta in (ajena, otra):
        with pytest.raises(PermissionError):
            workspace.remove_workspace(carpeta)
        assert carpeta.is_dir()
    # Cada copia va en una carpeta distinta, y al acabar se borran todas las de la operacion.
    segunda = workspace.free_workspace_path("prueba")
    assert segunda != propia
    segunda.mkdir()
    workspace.remove_workspace(propia)
    assert not propia.exists() and segunda.is_dir()
    workspace.remove_workspaces("prueba")

    assert [ruta.name for ruta in temporal.iterdir()] == ["otra_carpeta"]
    assert propia.parent == temporal
