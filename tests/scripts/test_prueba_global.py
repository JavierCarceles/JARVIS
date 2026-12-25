# -*- coding: ascii -*-
"""
La prueba global guiada (``scripts/prueba_global.py``): no se para con un fallo, se puede
continuar, no ensena datos personales y su resultado cabe en GitHub por muy largo que sea.

No lanza JARVIS ni pytest: los pasos son dobles. Solo se abren dos Python pequenos para
comprobar que la salida se guarda y que un programa colgado se corta.
"""

from __future__ import annotations

import importlib.util
import io
import signal
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

RAIZ = Path(__file__).resolve().parents[2]


def _cargar() -> Any:
    spec = importlib.util.spec_from_file_location("prueba_global", RAIZ / "scripts" / "prueba_global.py")
    assert spec is not None and spec.loader is not None
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = modulo  # las dataclasses buscan aqui su modulo
    spec.loader.exec_module(modulo)
    return modulo


pg = _cargar()


@pytest.fixture
def prueba(tmp_path) -> Any:
    nueva = pg.Prueba(empezada="2026-12-26 10:00", trabajo=tmp_path / "_trabajo")
    nueva.guardar()
    return nueva


def _paso(funcion: Any, clave: str = "x") -> Any:
    return pg.Paso(clave, "Nombre", "hace", "haces", "tarda", funcion)


# ---------------------------------------------------------------------------
# No se para y se puede continuar
# ---------------------------------------------------------------------------


def test_un_paso_que_revienta_se_anota_y_deja_seguir(prueba):
    def revienta(_prueba: Any) -> Any:
        raise RuntimeError("no hay pantalla")

    pg.hacer(prueba, _paso(revienta))
    pg.hacer(prueba, _paso(lambda _prueba: (pg.OK, "todo bien"), "y"))

    assert (prueba.pasos["x"]["estado"], prueba.pasos["y"]["estado"]) == (pg.FALLO, pg.OK)
    assert "no hay pantalla" in prueba.pasos["x"]["detalle"]
    assert "Traceback" in (prueba.trabajo / "99_error_x.log").read_text(encoding="utf-8")


def test_ctrl_c_salta_solo_ese_paso(prueba):
    def interrumpido(_prueba: Any) -> Any:
        raise KeyboardInterrupt

    pg.hacer(prueba, _paso(interrumpido))
    assert prueba.pasos["x"]["estado"] == pg.SALTADO


def test_lo_hecho_se_recupera_al_volver_a_abrirla(prueba):
    prueba.aplicaciones = "paint"
    pg.hacer(prueba, _paso(lambda _prueba: (pg.OK, "bien")))
    prueba.anotar("[OK] por voz, voz")

    otra = pg.Prueba.recuperar(prueba.trabajo)

    assert otra is not None
    assert (otra.pasos, otra.respuestas, otra.aplicaciones) == (prueba.pasos, ["[OK] por voz, voz"], "paint")
    prueba.fichero.write_text("{ a medias", encoding="utf-8")
    assert pg.Prueba.recuperar(prueba.trabajo) is None
    assert pg.Prueba.recuperar(prueba.trabajo / "no_existe") is None


def test_un_fichero_de_estado_bloqueado_no_para_la_prueba(prueba, monkeypatch):
    """En Windows, un antivirus que lo esta mirando no deja cambiarlo."""
    def ocupado(origen: Any, destino: Any) -> None:
        raise PermissionError(f"{origen} -> {destino}")

    monkeypatch.setattr(pg.os, "replace", ocupado)
    monkeypatch.setattr(pg.time, "sleep", lambda _segundos: None)

    pg.hacer(prueba, _paso(lambda _prueba: (pg.OK, "hecho")))

    assert prueba.pasos["x"]["estado"] == pg.OK


def test_si_no_deja_escribir_el_resultado_se_dice_y_no_se_pierde_nada(prueba, monkeypatch, capsys):
    def abierto(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("resultado_01.txt en uso")

    monkeypatch.setattr(pg, "escribir_partes", abierto)
    monkeypatch.setattr(pg.time, "sleep", lambda _segundos: None)
    monkeypatch.setattr(pg, "preguntar", lambda _texto: pytest.fail("no hay nada que subir"))

    pg._final(prueba)

    assert "resultado_01.txt en uso" in capsys.readouterr().out
    assert pg.Prueba.recuperar(prueba.trabajo) is not None


def test_no_borra_un_resultado_anterior_sin_preguntar(tmp_path, monkeypatch):
    monkeypatch.setattr(pg, "CARPETA", tmp_path)
    monkeypatch.setattr(pg.Prueba, "recuperar", classmethod(lambda _cls: None))
    anterior = tmp_path / ("resultado_%s_01.txt" % pg.SISTEMA)
    anterior.write_text("lo de ayer", encoding="utf-8")
    monkeypatch.setattr(pg, "preguntar", lambda _texto: "")
    assert pg._empezar_o_seguir(False) is None
    assert anterior.read_text(encoding="utf-8") == "lo de ayer"


def test_el_resultado_del_otro_sistema_ni_se_pregunta_ni_se_borra(tmp_path, monkeypatch):
    monkeypatch.setattr(pg, "CARPETA", tmp_path)
    monkeypatch.setattr(pg, "TRABAJO", tmp_path / "_trabajo")
    monkeypatch.setattr(pg.Prueba, "recuperar", classmethod(lambda _cls: None))
    # Sin guardar: esto lo pasa la propia prueba global, y su estado de verdad esta en esa carpeta.
    monkeypatch.setattr(pg.Prueba, "guardar", lambda _prueba: None)
    monkeypatch.setattr(pg, "preguntar", lambda _texto: pytest.fail("ese resultado no es de este sistema"))
    otro = tmp_path / "resultado_otro_01.txt"
    otro.write_text("el de alli", encoding="utf-8")

    assert pg._empezar_o_seguir(False) is not None
    pg.escribir_partes(iter(["lo de aqui\n"]), tmp_path)

    assert otro.read_text(encoding="utf-8") == "el de alli"


@pytest.mark.parametrize("respuesta, si", [
    ("s", True), ("S\u00ed.", True), ("si, subelo", True), ("vale venga", True), ("", False), ("n", False),
    ("ya lo hare yo", False), ("sin subir", False), ("sigue con el de antes", False), ("...", False), (pg.NADIE, False),
])
def test_solo_un_si_es_un_si(monkeypatch, respuesta, si):
    """De esto depende publicar el resultado o borrar el que habia."""
    monkeypatch.setattr(pg, "preguntar", lambda _texto: respuesta)
    assert pg.confirma("Lo subo?", por_defecto=False) is si


def test_cada_paso_explica_que_hace_y_los_atendidos_van_primero():
    pasos = pg.pasos()
    assert all(paso.que_hace and paso.que_haces and paso.tarda for paso in pasos)
    assert len({paso.clave for paso in pasos}) == len(pasos)
    atendidos = [paso.atendido for paso in pasos]
    assert atendidos == sorted(atendidos, reverse=True)


# ---------------------------------------------------------------------------
# Programas y pytest
# ---------------------------------------------------------------------------


def test_la_salida_de_un_programa_queda_guardada(prueba):
    assert pg.ejecutar(prueba, "eco", pg.python("-c", "print('hola'); raise SystemExit(3)")) == 3
    texto = (prueba.trabajo / "eco.log").read_text(encoding="utf-8")
    assert "hola" in texto and "[codigo 3 en" in texto


def test_un_programa_colgado_se_corta(prueba):
    empezo = time.monotonic()
    assert pg.ejecutar(prueba, "colgado", pg.python("-c", "import time; time.sleep(120)"), limite=1.0) is None
    assert time.monotonic() - empezo < 60
    assert "CORTADO" in (prueba.trabajo / "colgado.log").read_text(encoding="utf-8")


def test_los_programas_corren_como_los_lanza_el_usuario(monkeypatch):
    """Con PYTHONUTF8, Python no lee lo que contesta un Windows en espanol y lo abierto consta como cerrado."""
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.setenv("JARVIS_TEST_GUI_REAL", "1")

    entorno = pg._entorno(JARVIS_TEST_VOZ="1")

    assert "PYTHONUTF8" not in entorno and "JARVIS_TEST_GUI_REAL" not in entorno
    assert (entorno["PYTHONIOENCODING"], entorno["JARVIS_TEST_VOZ"]) == ("utf-8", "1")


def test_un_programa_que_no_existe_se_dice(prueba):
    assert pg.ejecutar(prueba, "nada", ["programa-que-no-existe-jarvis"]) == 127


def test_una_orden_corta_que_no_acaba_no_deja_colgada_la_prueba():
    """``ollama list`` deja Ollama en marcha con la salida abierta: leerla por una tuberia no acababa nunca."""
    empezo = time.monotonic()
    codigo, texto = pg._contesta(pg.python("-c", "import time; print('algo', flush=True); time.sleep(120)"), limite=1.0)
    assert codigo is None and "no contesta" in texto
    assert time.monotonic() - empezo < 60
    assert pg._contesta(pg.python("-c", "print('hola')")) == (0, "hola")
    assert pg._contesta(["programa-que-no-existe-jarvis"])[0] is None


def test_al_cerrar_la_ventana_no_queda_nada_en_marcha(monkeypatch):
    monkeypatch.setattr(pg, "_EN_MARCHA", [])
    proceso = pg._lanzar(pg.python("-c", "import time; time.sleep(120)"))

    with pytest.raises(SystemExit):
        pg._al_cerrar_la_ventana(signal.SIGTERM, None)

    assert proceso.wait(timeout=30) != 0


JUNIT = """<testsuites><testsuite><testcase classname="tests.a" name="test_bien"/>
<testcase classname="tests.a" name="test_mal"><failure message="assert 1 == 2">detalle del fallo</failure></testcase>
<testcase classname="tests.a" name="test_error"><error message="ImportError">sin modulo</error></testcase>
<testcase classname="tests.a" name="test_saltada"><skipped message="solo Windows"/></testcase></testsuite></testsuites>"""


@pytest.mark.parametrize("codigo, mal", [(1, 2), (None, 3), (3, 3)])
def test_los_fallos_de_pytest_se_cuentan_y_se_explican(prueba, monkeypatch, codigo, mal):
    def lanzado(_prueba: Any, nombre: str, *_args: Any, **_kwargs: Any) -> Any:
        (prueba.trabajo / (nombre + ".xml")).write_text(JUNIT, encoding="utf-8")
        return codigo

    monkeypatch.setattr(pg, "ejecutar", lanzado)
    cuenta = pg.pasar_pruebas(prueba, "10_core", ["tests/core"], 60)
    assert (cuenta["bien"], cuenta["mal"], cuenta["saltadas"]) == (1, mal, 1)
    guardado = (prueba.trabajo / "10_core.fallos").read_text(encoding="utf-8")
    assert "tests.a::test_mal" in guardado and "detalle del fallo" in guardado and "sin modulo" in guardado


@pytest.mark.parametrize("codigo", [None, 1, 0, 5])
def test_un_pytest_que_no_deja_nada_escrito_es_un_fallo(prueba, monkeypatch, codigo):
    """Sin pytest instalado, Python acaba con 1: contaba como cero fallos y el paso salia bien."""
    monkeypatch.setattr(pg, "ejecutar", lambda *_args, **_kwargs: codigo)
    cuenta = pg.pasar_pruebas(prueba, "10_core", ["tests/core"], 60)
    assert (cuenta["mal"], cuenta["entero"]) == (1, False)


def test_una_carpeta_que_se_cuelga_se_repite_fichero_a_fichero(prueba, monkeypatch):
    """Una prueba colgada dejaba sin pasar las demas de su carpeta."""
    pasados: List[Any] = []

    def pasar(_prueba: Any, nombre: str, rutas: Any, limite: float, **_entorno: str) -> Any:
        pasados.append((nombre, list(rutas), limite))
        entera = len(rutas) == 1 and rutas[0].endswith(".py")
        return {"bien": 2 if entera else 0, "mal": 0 if entera else 1, "saltadas": 0, "entero": entera}

    monkeypatch.setattr(pg, "pasar_pruebas", pasar)
    fuera = RAIZ / "tests" / "scripts" / "test_datos_portables.py"

    estado = pg._pasar_grupos(prueba, [("10_scripts", ["tests/scripts", f"--ignore={fuera}"])], 3600.0)

    sueltos = [rutas[0] for _nombre, rutas, _limite in pasados[1:]]
    assert "tests/scripts/test_prueba_global.py" in sueltos and "tests/scripts/test_datos_portables.py" not in sueltos
    assert {limite for _nombre, _rutas, limite in pasados[1:]} == {pg.LIMITE_FICHERO}
    assert estado == (pg.OK, "%d bien, 0 mal, 0 saltadas" % (2 * len(sueltos)))


def test_al_continuar_no_se_repiten_los_grupos_ya_pasados(prueba, monkeypatch):
    pasados: List[str] = []

    def pasar(_prueba: Any, nombre: str, *_args: Any, **_kwargs: Any) -> Any:
        pasados.append(nombre)
        return {"bien": 3, "mal": 1, "saltadas": 0}

    monkeypatch.setattr(pg, "pasar_pruebas", pasar)
    pg._pasar_grupos(prueba, [("10_core", ["tests/core"])], 60)
    seguida = pg.Prueba.recuperar(prueba.trabajo)
    veredicto = pg._pasar_grupos(seguida, [("10_core", ["tests/core"]), ("10_ear", ["tests/ear"])], 60)
    assert pasados == ["10_core", "10_ear"]
    assert veredicto == (pg.FALLO, "6 bien, 2 mal, 0 saltadas")


def test_un_paso_eterno_acaba_y_dice_lo_que_ha_quedado_sin_pasar(prueba, monkeypatch):
    monkeypatch.setattr(pg, "LIMITE_PASO", -1.0)
    monkeypatch.setattr(pg, "pasar_pruebas", lambda *_args, **_kwargs: pytest.fail("ya no hay tiempo"))
    estado, detalle = pg._pasar_grupos(prueba, [("10_core", ["tests/core"])], 60)
    assert estado == pg.FALLO and "SIN PASAR" in detalle and "10_core" in detalle


class _Jarvis:
    """JARVIS doble: contesta lo previsto y se cae con la orden que se le diga."""

    def __init__(self, cae_con: str = "") -> None:
        self.salida: List[str] = ["listo"]
        self.ordenes: List[str] = []
        self.cae_con = cae_con
        self.liberado = False

    def ordenar(self, orden: str) -> str:
        self.ordenes.append(orden)
        if orden == self.cae_con:
            raise AssertionError("no contesta")
        return "\u00bfLo cierro?" if orden.startswith("cierra") else "hecho"

    def liberar(self) -> None:
        self.liberado = True


def test_las_ordenes_se_hacen_todas_aunque_jarvis_se_caiga_en_una(prueba, monkeypatch):
    arrancados = [_Jarvis(cae_con="abre youtube"), _Jarvis()]
    pendientes = list(arrancados)
    monkeypatch.setattr(pg, "_arrancar_jarvis", lambda _prueba: pendientes.pop(0))
    monkeypatch.setattr(pg, "preguntar", lambda _texto: "")
    assert pg.paso_ordenes(prueba) == (pg.FALLO, "1 de %d ordenes mal" % len(pg._ordenes()))
    dichas = [orden for jarvis in arrancados for orden in jarvis.ordenes if orden != "si"]
    assert dichas == [frase for frase, _contestar, _esperado in pg._ordenes()]
    assert all(jarvis.liberado for jarvis in arrancados)
    assert arrancados[0].ordenes.count("si") == 1  # confirma lo que JARVIS pregunta


def test_si_jarvis_no_arranca_no_se_intenta_con_cada_orden(prueba, monkeypatch):
    intentos: List[int] = []
    monkeypatch.setattr(pg, "_arrancar_jarvis", lambda _prueba: intentos.append(1))
    assert pg.paso_ordenes(prueba)[0] == pg.FALLO
    assert len(intentos) == 1


def test_una_pregunta_de_jarvis_no_se_queda_para_la_orden_siguiente(prueba, monkeypatch):
    """Con la pregunta pendiente, "...en la pantalla 2" se tomaba por la segunda opcion."""
    jarvis = _Jarvis()
    monkeypatch.setattr(jarvis, "ordenar", lambda orden: jarvis.ordenes.append(orden) or (
        "\u00bfTe refieres a otra cosa?" if orden.startswith("abre") else "de acuerdo"))
    monkeypatch.setattr(pg, "preguntar", lambda _texto: "")

    assert pg._una_orden(prueba, jarvis, "abre el zampabollos", False, "Pregunta o dice que no esta.") is True
    assert jarvis.ordenes == ["abre el zampabollos", "no"]


@pytest.fixture(autouse=True)
def voz_elegida(tmp_path, monkeypatch) -> Path:
    """La voz que tiene puesta quien pasa la prueba: aqui, la de una carpeta temporal."""
    fichero = tmp_path / "voice_preference.json"
    monkeypatch.setattr(pg, "VOZ_ELEGIDA", fichero)
    return fichero


@pytest.mark.parametrize("antes", [b'{"voice": "em_alex"}', None])
def test_la_voz_que_cambia_una_orden_vuelve_a_ser_la_de_antes(prueba, monkeypatch, voz_elegida, antes):
    if antes is not None:
        voz_elegida.write_bytes(antes)
    monkeypatch.setattr(pg, "_dar_ordenes", lambda _prueba: voz_elegida.write_bytes(b'{"voice": "ef_dora"}'))

    pg.paso_ordenes(prueba)

    assert (voz_elegida.read_bytes() if voz_elegida.exists() else None) == antes


@pytest.mark.parametrize("instalados, faltan", [
    (["llama3:latest", "qwen3-vl:8b-instruct"], ["AVISO: falta el modelo qwen3-vl:8b de Ollama"]),
    (list(pg.MODELOS), []),
])
def test_los_modelos_se_miran_por_su_nombre_completo(monkeypatch, instalados, faltan):
    monkeypatch.setattr(pg, "_modelos_de_ollama", lambda: instalados)
    assert pg._faltan_modelos() == faltan


def test_ollama_cerrado_no_es_que_falten_los_modelos(monkeypatch):
    """Se pide abrirlo; antes se proponia volver a descargarlos."""
    respuestas = [None, list(pg.MODELOS)]
    pedido: List[str] = []
    monkeypatch.setattr(pg, "_modelos_de_ollama", lambda: respuestas.pop(0))
    monkeypatch.setattr(pg, "preguntar", lambda texto: pedido.append(texto) or "")
    assert pg._faltan_modelos() == []
    assert "Ollama no esta abierto" in pedido[0]

    monkeypatch.setattr(pg, "_modelos_de_ollama", lambda: None)
    assert ["Ollama no contesta" in aviso for aviso in pg._faltan_modelos()] == [True]


PERMISOS = "accessibility DISPONIBLE\nautomation NO_VERIFICADO se vera al usarla\n"


@pytest.mark.parametrize("codigo, salida, estado", [
    (0, PERMISOS, pg.OK),  # el de automatizacion no se puede saber: con el, el paso no se acababa nunca
    (0, PERMISOS + "microphone SIN_PERMISO concedelo", pg.FALLO),
    (1, "Traceback", pg.FALLO),
])
def test_los_permisos_que_macos_no_dice_no_impiden_seguir(prueba, monkeypatch, codigo, salida, estado):
    def mirar(_prueba: Any, nombre: str, *_args: Any, **_kwargs: Any) -> int:
        (prueba.trabajo / (nombre + ".log")).write_text(salida, encoding="utf-8")
        return codigo

    monkeypatch.setattr(pg, "ejecutar", mirar)
    monkeypatch.setattr(pg, "preguntar", lambda _texto: "")
    assert pg.paso_permisos(prueba)[0] == estado


@pytest.mark.parametrize("respuesta, es", [
    ("", True), ("si", True), ("S\u00ed.", True), ("vale", True), ("OK!", True),
    ("no", False), ("se abrieron dos", False), (pg.NADIE, False),
])
def test_un_si_se_entiende_de_varias_formas(respuesta, es):
    assert pg.es_si(respuesta) is es


def test_sin_teclado_nadie_ha_dicho_que_si(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert pg.preguntar("Ha pasado eso?") == pg.NADIE
    assert pg.confirma("Lo instalo?") is False


def test_no_se_queda_ninguna_prueba_fuera_ni_se_pasa_dos_veces():
    sueltas = [rutas[0] for _nombre, rutas in pg.grupos_con_ventanas()]
    en_carpetas = [ruta for _nombre, rutas in pg.grupos_sin_ventanas() for ruta in pg._ficheros_de(rutas)]
    todas = {fichero.relative_to(RAIZ).as_posix() for fichero in (RAIZ / "tests").rglob("test_*.py")}

    assert set(sueltas) | set(en_carpetas) == todas
    assert len(sueltas) + len(en_carpetas) == len(todas)


def test_las_que_tocan_el_equipo_van_una_a_una_y_nunca_el_escaneo_completo():
    grupos = pg.grupos_con_ventanas()
    ficheros = [Path(rutas[0]).name for _nombre, rutas in grupos]
    assert all(len(rutas) == 1 for _nombre, rutas in grupos)
    assert "test_main_clean_start_entorno_real.py" in ficheros
    assert not pg.NUNCA & set(ficheros)
    assert len({nombre for nombre, _rutas in grupos}) == len(grupos)


# ---------------------------------------------------------------------------
# El resultado
# ---------------------------------------------------------------------------


def _sin_avisos(partes: List[Path]) -> str:
    lineas = "".join(parte.read_text(encoding="utf-8") for parte in partes).splitlines()
    return "\n".join(linea for linea in lineas if linea and not linea.startswith(("[CONTINUA EN", "[CONTINUACION DE")))


def test_un_resultado_enorme_se_reparte_en_ficheros_sin_perder_nada(tmp_path):
    lineas = ["linea %05d de una salida muy larga" % numero for numero in range(3000)]
    (tmp_path / ("resultado_%s_09.txt" % pg.SISTEMA)).write_text("de otra prueba", encoding="utf-8")

    partes = pg.escribir_partes(iter(linea + "\n" for linea in lineas), tmp_path, limite=10_000)

    assert [parte.name for parte in partes] == [
        "resultado_%s_%02d.txt" % (pg.SISTEMA, n) for n in range(1, len(partes) + 1)]
    assert len(partes) > 5 and all(parte.stat().st_size <= 10_000 for parte in partes)
    assert _sin_avisos(partes) == "\n".join(lineas)
    assert "[CONTINUA EN %s]" % partes[1].name in partes[0].read_text(encoding="utf-8")
    assert sorted(tmp_path.glob("resultado_*.txt")) == partes


def test_si_cabe_es_un_solo_fichero_y_una_linea_gigante_tambien_cabe(tmp_path):
    partes = pg.escribir_partes(iter(["poco\n"]), tmp_path / "a", limite=10_000)
    assert [parte.read_text(encoding="utf-8") for parte in partes] == ["poco\n"]
    gigante = pg.escribir_partes(iter(["x" * 90_000]), tmp_path / "b", limite=10_000)
    assert all(parte.stat().st_size <= 10_000 for parte in gigante)


def test_cada_parte_cabe_en_github():
    assert pg.LIMITE_PARTE <= 25_000_000


def test_no_salen_datos_personales(monkeypatch):
    monkeypatch.setattr(pg.Path, "home", classmethod(lambda _cls: Path("/Users/anamaria")))
    monkeypatch.setattr(pg.platform, "node", lambda: "PC-DE-ANA.local")
    texto = pg.redactar(
        "C:\\Users\\Ana Maria\\x.py | c:/users/ana/y | \"C:\\\\Users\\\\ana\\\\z\" | /Users/anamaria/JARVIS/main.py | "
        "/home/ana/a | ana.maria+1@correo.com | equipo pc-de-ana | Anamaria")
    minusculas = texto.lower()
    assert "anamaria" not in minusculas and "correo.com" not in minusculas and "pc-de-ana" not in minusculas
    assert "\\ana\\" not in minusculas and "/ana/" not in minusculas
    assert "JARVIS/main.py" in texto


def test_no_salen_los_titulos_de_las_ventanas_del_usuario():
    texto = pg.redactar(
        "WindowInfo(window_id=5, title='Factura de Ana', pid=7) | {'title': \"Ana's doc\"} | "
        '{"title": "el \\"secreto\\" de Ana", "pid": 3} | foreground_title="Banco" | '
        "title='JARVIS GUI Calibration Fixture' | title=''")
    assert not [privado for privado in ("Factura", "Ana", "secreto", "Banco") if privado in texto]
    assert "window_id=5" in texto and "pid=7" in texto and '"pid": 3' in texto
    assert "title='JARVIS GUI Calibration Fixture' | title=''" in texto  # la ventana de prueba si


def test_no_salen_los_programas_que_mas_se_usan():
    texto = pg.redactar("JARVIS: No se mide. Lo que m\u00e1s usas: Chrome, WhatsApp, Banco.\nJARVIS: hecho")
    assert texto == "JARVIS: No se mide. Lo que m\u00e1s usas: <programas>\nJARVIS: hecho"


def test_tapar_una_carpeta_que_se_va_a_publicar(tmp_path, monkeypatch):
    monkeypatch.setattr(pg.Path, "home", classmethod(lambda _cls: Path("/Users/anamaria")))
    (tmp_path / "06a.txt").write_text("C:\\Users\\anamaria\\JARVIS title='Banco' passed", encoding="utf-8")
    pg.tapar(tmp_path)
    texto = (tmp_path / "06a.txt").read_text(encoding="utf-8")
    assert "anamaria" not in texto and "Banco" not in texto and texto.endswith("passed")


def test_quitar_datos_de_un_texto_enorme_es_rapido():
    inicio = time.monotonic()
    pg.redactar("a@" * 50_000 + "/Users/" * 15_000 + "x" * 100_000 + "title='" * 15_000 + "title=\"" + "y" * 100_000)
    assert time.monotonic() - inicio < 5.0


def test_el_resultado_empieza_por_el_resumen_y_los_fallos(prueba):
    prueba.pasos["equipo"] = {"estado": pg.OK, "detalle": "Windows", "segundos": 1.0}
    (prueba.trabajo / "10_core.log").write_text("salida completa", encoding="utf-8")
    (prueba.trabajo / "10_core.fallos").write_text("tests.a::test_mal\nmotivo", encoding="utf-8")
    texto = "".join(pg.componer(prueba))
    assert texto.index("Este ordenador") < texto.index("tests.a::test_mal") < texto.index("salida completa")
    assert "SIN HACER" in texto


# ---------------------------------------------------------------------------
# Subirlo
# ---------------------------------------------------------------------------


class _Git:
    """Anota las ordenes; ``codigos`` dice cuales fallan."""

    def __init__(self) -> None:
        self.hechas: List[Any] = []
        self.codigos: Dict[str, Any] = {}

    def __call__(self, *argumentos: str) -> Any:
        self.hechas.append(argumentos)
        return self.codigos.get(argumentos[0], 0), "motivo"


@pytest.fixture
def git(monkeypatch) -> _Git:
    falso = _Git()
    monkeypatch.setattr(pg, "_git", falso)
    return falso


def test_solo_se_sube_el_resultado_y_sin_forzar(git):
    assert pg.subir() is True
    assert [orden[0] for orden in git.hechas] == ["diff", "rm", "add", "commit", "push"]
    # No la carpeta entera: puede haber dentro algo sin tapar, y el repositorio es publico.
    assert git.hechas[2] == ("add", "-A", "--", "resultado_prueba_global/resultado_%s_*.txt" % pg.SISTEMA)
    assert not any("force" in parte or parte == "-f" for orden in git.hechas for parte in orden)
    assert "--cached" in git.hechas[1]


@pytest.mark.parametrize("falla, ultima", [("diff", "diff"), ("commit", "commit"), ("push", "push")])
def test_si_git_no_puede_se_dice_y_no_se_insiste(git, falla, ultima):
    git.codigos[falla] = 1
    assert pg.subir() is False
    assert git.hechas[-1][0] == ultima


@pytest.mark.parametrize("codigo, dicho", [(1, "cambios preparados"), (129, "git no funciona"), (None, "git no funciona")])
def test_un_git_que_no_funciona_no_se_confunde_con_cambios_preparados(git, capsys, codigo, dicho):
    git.codigos["diff"] = codigo
    assert pg.subir() is False
    assert dicho in capsys.readouterr().out
