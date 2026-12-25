# -*- coding: ascii -*-
"""
La prueba global (``scripts/prueba_global.py``): no pregunta nada, no se para con un fallo,
se puede continuar, no ensena datos personales y su resultado cabe en GitHub y se sube solo.

No lanza JARVIS ni las demas pruebas: los pasos son dobles. Solo se abren unos cuantos Python
pequenos para comprobar que la salida se guarda y que lo que se cuelga se corta.
"""

from __future__ import annotations

import importlib.util
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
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
    return pg.Paso(clave, "Nombre", "hace", "tarda", funcion)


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
    prueba.version = "codigo de hoy"
    pg.hacer(prueba, _paso(lambda _prueba: (pg.OK, "bien")))
    prueba.anotar("[OK] orden 'que hora es'")

    otra = pg.Prueba.recuperar(prueba.trabajo)

    assert otra is not None
    assert (otra.pasos, otra.notas, otra.version) == (prueba.pasos, ["[OK] orden 'que hora es'"], "codigo de hoy")
    prueba.fichero.write_text("{ a medias", encoding="utf-8")
    assert pg.Prueba.recuperar(prueba.trabajo) is None
    assert pg.Prueba.recuperar(prueba.trabajo / "no_existe") is None


@pytest.mark.parametrize("version, sigue", [("la de ahora", True), ("la de ayer", False)])
def test_solo_sigue_lo_que_quedo_a_medias_con_el_mismo_codigo(prueba, monkeypatch, version, sigue):
    prueba.version = version
    pg.hacer(prueba, _paso(lambda _prueba: (pg.OK, "bien")))
    monkeypatch.setattr(pg, "TRABAJO", prueba.trabajo)
    monkeypatch.setattr(pg, "_version", lambda: "la de ahora")
    monkeypatch.setattr(pg.Prueba, "recuperar", classmethod(lambda _cls: prueba))
    # Sin guardar: esto lo pasa la propia prueba global, y su estado de verdad esta en su carpeta.
    monkeypatch.setattr(pg.Prueba, "guardar", lambda _prueba: None)

    seguida = pg._empezar_o_seguir()

    assert (seguida is prueba, prueba.trabajo.exists()) == (sigue, sigue)
    assert seguida.version == "la de ahora"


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

    assert pg._escribir_resultado(prueba) == []

    assert "resultado_01.txt en uso" in capsys.readouterr().out
    assert pg.Prueba.recuperar(prueba.trabajo) is not None


@pytest.mark.parametrize("subido", [True, False])
def test_lo_hecho_solo_se_borra_cuando_el_resultado_ha_llegado(prueba, monkeypatch, capsys, tmp_path, subido):
    """Si no se ha podido subir, se vuelve a intentar con lo mismo."""
    monkeypatch.setattr(pg, "CARPETA", tmp_path / "vacia")
    monkeypatch.setattr(pg, "subir", lambda _partes: subido)
    monkeypatch.setattr(pg, "_traer_lo_nuevo", lambda: True)

    assert pg._entregar([prueba.fichero], prueba.trabajo) is subido

    assert prueba.fichero.exists() is not subido
    assert ("SUBIDO A GITHUB" in capsys.readouterr().out) is subido


def test_el_resultado_del_otro_sistema_no_se_borra(tmp_path):
    otro = tmp_path / "resultado_otro_01.txt"
    otro.write_text("el de alli", encoding="utf-8")
    pg.escribir_partes(iter(["lo de aqui\n"]), tmp_path)
    assert otro.read_text(encoding="utf-8") == "el de alli"


@pytest.mark.parametrize("fichero, espera", [
    ("scripts/prueba_global.py", "input("), ("prueba_global.bat", "pause"), ("prueba_global.command", "read -"),
])
def test_no_pregunta_nada_ni_espera_a_que_se_pulse_una_tecla(fichero, espera):
    assert espera not in (RAIZ / fichero).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Se repite sola hasta que sale todo bien
# ---------------------------------------------------------------------------


@pytest.fixture
def sola(monkeypatch, tmp_path) -> Any:
    """El bucle sin git ni pasadas de verdad. Cada correccion llega a la tercera vez que se mira."""
    estado = SimpleNamespace(codigos=[], pasadas=[], mirado=0, entregas=[], trabajo=tmp_path / "_trabajo")

    def mirar() -> bool:
        estado.mirado += 1
        return True

    def pasada() -> int:
        estado.pasadas.append(estado.mirado)
        estado.trabajo.mkdir(exist_ok=True)
        (estado.trabajo / pg._Partes.nombre(1)).write_text("resultado", encoding="utf-8")
        return estado.codigos.pop(0)

    monkeypatch.setattr(pg, "TRABAJO", estado.trabajo)
    monkeypatch.setattr(pg, "_rescatar", lambda: False)
    monkeypatch.setattr(pg, "_este_programa", lambda: "el mismo")
    monkeypatch.setattr(pg, "_version", lambda: estado.mirado // 3)
    monkeypatch.setattr(pg, "_traer_lo_nuevo", mirar)
    monkeypatch.setattr(pg, "_lanzar_pasada", pasada)
    monkeypatch.setattr(pg, "_entregar", lambda partes, _trabajo: estado.entregas.append(len(partes)) or True)
    monkeypatch.setattr(pg.time, "sleep", lambda _segundos: None)
    return estado


def test_repite_con_cada_correccion_hasta_que_sale_todo_bien(sola):
    sola.codigos = [pg.CON_FALLOS, pg.CON_FALLOS, 0]

    pg._hasta_que_salga_todo()

    assert sola.pasadas == [0, 3, 6]  # ni antes de que llegue la correccion, ni despues de salir todo bien
    assert sola.entregas == [1, 1, 1]


def test_si_no_se_puede_subir_insiste_antes_de_seguir(sola, monkeypatch):
    intentos = iter([False, False, True])
    monkeypatch.setattr(pg, "_entregar", lambda _partes, _trabajo: next(intentos))
    sola.codigos = [0]

    pg._hasta_que_salga_todo()

    assert next(intentos, "ninguno") == "ninguno"


def test_un_resultado_rescatado_se_entrega_sin_repetir_la_pasada(sola, monkeypatch):
    sola.trabajo.mkdir()
    (sola.trabajo / pg._Partes.nombre(1)).write_text("rescatado", encoding="utf-8")
    monkeypatch.setattr(pg, "_rescatar", lambda: True)
    sola.codigos = [0]

    pg._hasta_que_salga_todo()

    assert (sola.entregas, sola.pasadas) == ([1, 1], [3])


@pytest.mark.parametrize("acaba, pasadas", [(0, [0]), (1, [0, 3])])
def test_si_cambia_este_programa_sigue_el_nuevo_y_si_falla_continua_el_de_antes(sola, monkeypatch, acaba, pasadas):
    """Si el nuevo no arranca y el de antes ya no esta, nadie podria mandar otra correccion."""
    monkeypatch.setattr(pg, "_este_programa", lambda: "el nuevo" if sola.mirado else "el de antes")
    monkeypatch.setattr(pg.subprocess, "Popen", lambda orden: orden)
    monkeypatch.setattr(pg, "_hasta_que_acabe", lambda _proceso: acaba)
    sola.codigos = [pg.CON_FALLOS, 0]

    pg._hasta_que_salga_todo()

    assert sola.pasadas == pasadas


@pytest.mark.parametrize("codigo, dice", [
    ("import time; time.sleep(120)", "cortada: se habia colgado"),
    ("raise RuntimeError('no arranca')", "RuntimeError: no arranca"),
])
def test_una_pasada_que_no_llega_al_final_deja_dicho_por_que(tmp_path, monkeypatch, codigo, dice):
    pasada = tmp_path / "pasada.py"
    pasada.write_text(codigo, encoding="utf-8")
    monkeypatch.setattr(pg, "__file__", str(pasada))
    monkeypatch.setattr(pg, "TRABAJO", tmp_path)
    monkeypatch.setattr(pg, "LIMITE_PASADA", 3 - 30 * pg.MINUTO)
    hecho = tmp_path / pg._Partes.nombre(1)
    hecho.write_text("lo que le dio tiempo a hacer", encoding="utf-8")

    assert pg._lanzar_pasada() == pg.CON_FALLOS

    texto = hecho.read_text(encoding="utf-8")
    assert texto.startswith(pg.CABECERA) and dice in texto and "lo que le dio tiempo a hacer" in texto


@pytest.mark.parametrize("limite, estados, codigo, subidas", [
    (60.0, [pg.OK, pg.OK, pg.BLOQUEADO], 0, 1),  # la automejora no cuenta: necesita una clave de OpenAI
    (60.0, [pg.FALLO, pg.OK, pg.BLOQUEADO], pg.CON_FALLOS, 1),
    (-1.0, [pg.OK, pg.OK, pg.OK], pg.CON_FALLOS, 0),  # sin tiempo no empieza ningun paso
])
def test_una_pasada_solo_es_perfecta_si_sale_bien_todo(prueba, monkeypatch, limite, estados, codigo, subidas):
    subido: List[Any] = []
    monkeypatch.setattr(pg, "LIMITE_PASADA", limite)
    monkeypatch.setattr(pg, "_empezar_o_seguir", lambda: prueba)
    monkeypatch.setattr(pg, "subir", subido.append)
    monkeypatch.setattr(pg, "pasos", lambda: [
        _paso(lambda _prueba, estado=estado: (estado, "x"), clave)
        for clave, estado in zip(("equipo", "sin_ventanas", "automejora"), estados)])

    assert pg._pasada() == codigo

    assert len(subido) == subidas  # el paso largo se sube sin esperar al final
    assert (prueba.trabajo / pg._Partes.nombre(1)).is_file()


def test_las_ordenes_que_abren_el_navegador_van_despues_de_las_pruebas_que_lo_necesitan_cerrado():
    claves = [paso.clave for paso in pg.pasos()]
    assert len(set(claves)) == len(claves)
    assert claves.index("dependencias") < claves.index("con_ventanas") < claves.index("ordenes")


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


def test_una_prueba_colgada_se_corta_sola_y_dice_cual_es(prueba, monkeypatch, tmp_path):
    """Antes se quedaba esperando hasta gastar el limite de todo su grupo."""
    colgada = tmp_path / "test_colgada.py"
    colgada.write_text("import time\ndef test_que_no_acaba():\n    time.sleep(120)\n", encoding="utf-8")
    monkeypatch.setattr(pg, "COLGADA", 2 - pg.MINUTO)
    empezo = time.monotonic()

    cuenta = pg.pasar_pruebas(prueba, "10_colgada", [str(colgada)], 100.0)

    assert time.monotonic() - empezo < 90
    assert (cuenta["mal"], cuenta["entero"]) == (1, False)
    assert "se quedo en" in cuenta["fallos"][0] and "test_colgada.py::test_que_no_acaba" in cuenta["fallos"][0]


def test_una_prueba_que_no_acaba_falla_ella_sola_y_las_demas_se_pasan(prueba, monkeypatch, tmp_path):
    """El corte de ``tests/conftest.py``: aunque el codigo se quede con cualquier ``Exception``."""
    fichero = tmp_path / "test_eterna.py"
    fichero.write_text(
        "import time\ndef test_eterna():\n    while True:\n        try:\n            time.sleep(0.05)\n"
        "        except Exception:\n            pass\n\n\ndef test_buena():\n    pass\n", encoding="utf-8")
    # Solo el corte: el resto del conftest de verdad prepara un catalogo que aqui no hace falta.
    (tmp_path / "conftest.py").write_text("from tests.conftest import pytest_runtest_protocol\n", encoding="utf-8")
    monkeypatch.setattr(pg, "COLGADA", 2.0)

    cuenta = pg.pasar_pruebas(prueba, "10_eterna", [str(fichero)], 100.0)

    assert (cuenta["bien"], cuenta["mal"], cuenta["entero"]) == (1, 1, True)
    assert "test_eterna" in cuenta["fallos"][0] and "se ha cortado" in cuenta["fallos"][0]


def test_un_pytest_que_acaba_y_no_se_cierra_no_se_repite(prueba, monkeypatch):
    """Su informe ya esta escrito: se corta al poco y vale lo que dice."""
    informe = prueba.trabajo / "10_core.xml"
    codigo = "import pathlib, time; pathlib.Path(%r).write_text(%r); time.sleep(120)" % (str(informe), JUNIT)
    monkeypatch.setattr(pg, "CIERRE", 1.0)
    monkeypatch.setattr(pg, "python", lambda *_orden: [sys.executable, "-c", codigo])
    empezo = time.monotonic()

    cuenta = pg.pasar_pruebas(prueba, "10_core", ["tests/core"], 100.0)

    assert time.monotonic() - empezo < 60
    assert (cuenta["bien"], cuenta["mal"], cuenta["entero"]) == (1, 3, True)
    assert "no se cerraba" in cuenta["fallos"][-1]


def test_un_programa_que_no_dice_nada_se_corta_y_uno_que_habla_no(prueba):
    callado = "import time; time.sleep(120)"
    habla = "import time\nfor _ in range(12):\n    print('voy'); time.sleep(0.6)"  # mas de lo que se espera a uno callado
    assert pg.ejecutar(prueba, "callado", pg.python("-c", callado), 100.0, 2.0) is None
    assert pg.ejecutar(prueba, "habla", pg.python("-c", habla), 100.0, 5.0) == 0


def test_ctrl_c_salta_solo_lo_que_estaba_en_marcha(prueba, monkeypatch):
    """Saltaba el paso entero: ocho carpetas se quedaron sin pasar por una prueba colgada."""
    def pasar(_prueba: Any, nombre: str, *_args: Any, **_kwargs: Any) -> Any:
        if nombre == "10_core":
            raise KeyboardInterrupt
        return {"bien": 3, "mal": 0, "saltadas": 0}

    monkeypatch.setattr(pg, "pasar_pruebas", pasar)

    estado, detalle = pg._pasar_grupos(prueba, [("10_core", ["tests/core"]), ("10_ear", ["tests/ear"])], 60)

    assert (estado, detalle) == (pg.FALLO, "3 bien, 0 mal, 0 saltadas; SIN PASAR: 10_core")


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


def _escritorio(*ventanas: Any, hay_dos: bool = False) -> Any:
    vistas = [v if isinstance(v, tuple) else (v, False) for v in ventanas]
    return {"hay_dos": hay_dos, "ventanas": vistas, "todas": [nombre for nombre, _en_la_dos in vistas]}


@pytest.fixture
def escritorio(monkeypatch) -> List[Any]:
    """Lo que se ve cada vez que se miran las ventanas; el ultimo se repite. Sin esperas."""
    vistos: List[Any] = [_escritorio()]
    monkeypatch.setattr(pg, "_mirar_ventanas", lambda: vistos.pop(0) if len(vistos) > 1 else vistos[0])
    monkeypatch.setattr(pg.time, "sleep", lambda _segundos: None)
    monkeypatch.setattr(pg, "ESPERA_DE_VENTANAS", 0.0)
    return vistos


def _orden(frase: str, cumple: bool = True, **opciones: Any) -> Any:
    return pg.Orden(frase, "lo que sea", lambda _dicho, _antes, _ahora: cumple, **opciones)


def test_las_ordenes_se_hacen_todas_aunque_jarvis_se_caiga_en_una(prueba, monkeypatch, escritorio):
    del escritorio  # sin ventanas
    ordenes = [_orden("abre a"), _orden("se cae"), _orden("cierra a", contestar=True), _orden("no lo hace", cumple=False)]
    arrancados = [_Jarvis(cae_con="se cae"), _Jarvis()]
    pendientes = list(arrancados)
    monkeypatch.setattr(pg, "_ordenes", lambda: ordenes)
    monkeypatch.setattr(pg, "_arrancar_jarvis", lambda _prueba: pendientes.pop(0))

    assert pg.paso_ordenes(prueba) == (pg.FALLO, "2 de 4 ordenes mal")

    assert [jarvis.ordenes for jarvis in arrancados] == [["abre a", "se cae"], ["cierra a", "si", "no lo hace"]]
    assert all(jarvis.liberado for jarvis in arrancados)
    assert "NO HA PASADO: lo que sea" in prueba.notas[-1]


def test_si_jarvis_no_arranca_no_se_intenta_con_cada_orden(prueba, monkeypatch, escritorio):
    del escritorio
    intentos: List[int] = []
    monkeypatch.setattr(pg, "_arrancar_jarvis", lambda _prueba: intentos.append(1))
    assert pg.paso_ordenes(prueba)[0] == pg.FALLO
    assert len(intentos) == 1


def test_una_pregunta_de_jarvis_no_se_queda_para_la_orden_siguiente(prueba, monkeypatch, escritorio):
    """Con la pregunta pendiente, "...en la pantalla 2" se tomaba por la segunda opcion."""
    del escritorio
    jarvis = _Jarvis()
    monkeypatch.setattr(jarvis, "ordenar", lambda orden: jarvis.ordenes.append(orden) or (
        "\u00bfTe refieres a otra cosa?" if orden.startswith("abre") else "de acuerdo"))

    assert pg._una_orden(prueba, jarvis, _orden("abre el zampabollos"), _escritorio())[0] is True
    assert jarvis.ordenes == ["abre el zampabollos", "no"]


MINIMIZADO = {"hay_dos": False, "ventanas": [], "todas": ["mi carta | notepad.exe"]}
SIN_PODER_MIRAR = {"hay_dos": False, "ventanas": [], "todas": None}


@pytest.mark.parametrize("al_empezar", [_escritorio("mi carta | notepad.exe"), MINIMIZADO, SIN_PODER_MIRAR])
def test_lo_que_ya_estaba_abierto_no_se_toca(prueba, monkeypatch, escritorio, al_empezar):
    """Cerrarlo podria perder algo sin guardar. Si no se han podido mirar las ventanas, tampoco se arriesga."""
    escritorio[:] = [al_empezar]
    jarvis = _Jarvis()
    monkeypatch.setattr(pg, "_ordenes", lambda: [_orden("cierra el bloc", programa=pg.EDITOR), _orden("que hora es")])
    monkeypatch.setattr(pg, "_arrancar_jarvis", lambda _prueba: jarvis)

    assert pg.paso_ordenes(prueba)[0] == pg.OK
    assert jarvis.ordenes == ["que hora es"]


def test_la_calculadora_que_windows_deja_escondida_no_cuenta_como_abierta():
    escondida = {"hay_dos": False, "ventanas": [], "todas": ["calculadora | applicationframehost.exe"]}
    assert pg._puede_ser_tuyo(escondida, pg.CALCULADORA) is False
    assert pg._puede_ser_tuyo(_escritorio("calculadora | applicationframehost.exe"), pg.CALCULADORA) is True


def test_se_espera_a_que_la_ventana_aparezca(prueba, monkeypatch, escritorio):
    escritorio[:] = [_escritorio(), _escritorio("nueva pestana | chrome.exe"), _escritorio("youtube | chrome.exe")]
    monkeypatch.setattr(pg, "ESPERA_DE_VENTANAS", 60.0)
    youtube = next(orden for orden in pg._ordenes() if orden.frase == "abre youtube")
    assert pg._una_orden(prueba, _Jarvis(), youtube, _escritorio())[0] is True


NADA, BLOC, CALC = _escritorio(), _escritorio("sin titulo | notepad.exe"), _escritorio("calculadora | applicationframehost.exe")


@pytest.mark.parametrize("empieza, dicho, antes, ahora, cumple", [
    ("que puedes hacer", "puedo abrir y cerrar aplicaciones", NADA, NADA, True),
    ("que puedes hacer", "no entendi tu solicitud", NADA, NADA, False),
    ("cierra la calculadora", "cerrada", CALC, NADA, True),
    ("cierra la calculadora", "cerrada", CALC, CALC, False),
    ("abre la calculadora", "abierta", NADA, _escritorio(("calculadora | x", True), hay_dos=True), True),
    ("abre la calculadora", "abierta", NADA, _escritorio(("calculadora | x", False), hay_dos=True), False),
    ("abre la calculadora", "he hecho 1 de 2 pasos y despues ha fallado", NADA,
     _escritorio(("calculadora | x", True), hay_dos=True), False),
    ("abre la calculadora", "abierta, pero no hay pantalla 2", NADA, CALC, True),
    ("abre la calculadora", "abierta en la pantalla 2", NADA, CALC, False),
    ("abre el zampabollos", "no encuentro ese programa", NADA, NADA, True),
    ("abre el zampabollos", "abierto", NADA, NADA, False),
    ("abre el zampabollos", "aplicacion no encontrada: zampabollos galactico", NADA, NADA, True),
    ("abre el zampabollos", "aplicacion no encontrada: nissaxter", NADA, NADA, False),
    ("cuentame un chiste", "van dos y se cae el de en medio", NADA, NADA, True),
    ("cuentame un chiste", "eso todavia no lo se hacer: contar un chiste", NADA, NADA, False),
    ("que aplicaciones", "el tiempo en primer plano no se mide", NADA, NADA, True),
    ("abre youtube", "abierto", NADA, _escritorio("youtube - google chrome | chrome.exe"), True),
    ("abre youtube", "abierto", NADA, _escritorio("nueva pestana | chrome.exe"), False),
    ("busca gatos", "hecho", NADA, _escritorio("gatos - buscar con google | firefox.exe"), True),
])
def test_cada_orden_se_comprueba_por_lo_que_ha_pasado(empieza, dicho, antes, ahora, cumple):
    orden = next(orden for orden in pg._ordenes() if orden.frase.startswith(empieza))
    assert bool(orden.cumple(dicho, antes, ahora)) is cumple


def test_abrir_dos_veces_el_editor_deja_una_ventana():
    abre, otra_vez, cierra = [orden for orden in pg._ordenes() if orden.programa == pg.EDITOR]
    dos = _escritorio("sin titulo | notepad.exe", "sin titulo | notepad.exe")
    assert abre.cumple("abierto", NADA, BLOC) and not abre.cumple("abierto", NADA, NADA) and not abre.cumple("abierto", NADA, dos)
    assert otra_vez.cumple("ya estaba", BLOC, BLOC) and not otra_vez.cumple("abierto", BLOC, dos)
    assert not otra_vez.cumple("ya estaba", NADA, NADA)  # si no se abrio la primera, tampoco vale
    assert cierra.cumple("cerrado", BLOC, NADA) and not cierra.cumple("cerrado", BLOC, BLOC)
    assert abre.cumple("abierto", NADA, _escritorio("x | notepad.exe", "y | notepad++.exe"))  # notepad++ es otro


@pytest.mark.parametrize("dicho, es", [
    ("son las 17:05", True), ("son las 5 y 05 de la tarde", True), ("las 17.06", True), ("son las 17:20", False),
    ("son las cinco", False), ("hoy es dia 25", False),
])
def test_la_hora_que_dice_es_la_que_es(monkeypatch, dicho, es):
    monkeypatch.setattr(pg.time, "localtime", lambda: time.struct_time((2026, 12, 25, 17, 5, 0, 4, 359, 0)))
    assert pg._dice_la_hora(dicho) is es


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


@pytest.mark.parametrize("abierto", [True, False])
def test_ollama_se_abre_solo_y_solo_se_cierra_si_lo_ha_abierto_ella(tmp_path, monkeypatch, abierto):
    programa = tmp_path / "ollama.exe"
    programa.write_text("", encoding="utf-8")
    hecho: List[Any] = []
    monkeypatch.setattr(pg.shutil, "which", lambda _nombre: None)  # recien instalado no esta en el PATH
    monkeypatch.setattr(pg, "OLLAMA", (str(tmp_path / "no_esta"), str(programa)))
    monkeypatch.setattr(pg, "_modelos_de_ollama", lambda: [] if abierto or hecho else None)
    monkeypatch.setattr(pg, "_lanzar", lambda orden, **_opciones: hecho.append(orden) or "proceso")
    monkeypatch.setattr(pg, "_cortar", hecho.append)

    with pg._ollama_abierto():
        assert pg._modelos_de_ollama() == []

    assert hecho == ([] if abierto else [[str(programa), "serve"], "proceso"])


def test_sin_ollama_se_dice_en_vez_de_pedir_que_se_abra(monkeypatch):
    monkeypatch.setattr(pg, "_modelos_de_ollama", lambda: None)
    assert ["Ollama no esta instalado" in aviso for aviso in pg._faltan_modelos()] == [True]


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
    assert pg.paso_permisos(prueba)[0] == estado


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


def test_no_salen_claves_ni_contrasenas():
    clave, contrasena = "a1B2c3D4" * 4, "miclave99"
    texto = pg.redactar(" | ".join((
        "sk-" + clave, "ghp_" + clave, "Authorization: Bearer " + clave, "https://ana:%s@github.com/x.git" % contrasena)))
    assert clave not in texto and contrasena not in texto
    assert "github.com/x.git" in texto and "Authorization" in texto


def test_no_sale_lo_que_hay_en_las_carpetas_del_usuario_pero_si_las_rutas_del_proyecto(monkeypatch):
    monkeypatch.setattr(pg, "RAIZ", Path("/Users/ana/Desktop/JARVIS"))
    texto = pg.redactar("C:\\Users\\ana\\Documents\\Factura banco.pdf\n/Users/ana/OneDrive - Casa/Escritorio/carta.txt\n"
                        "/Users/ana/Desktop/JARVIS/src/core/log.py:7")
    assert "Factura" not in texto and "carta" not in texto
    assert "<JARVIS>/src/core/log.py:7" in texto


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
    """Anota las ordenes. ``codigos`` dice con que acaba cada una; el ultimo se repite."""

    def __init__(self) -> None:
        self.hechas: List[Any] = []
        self.codigos: Dict[str, List[int]] = {}
        self.dicho: Dict[str, str] = {}
        self.mezcla_a_medias = False

    def __call__(self, *argumentos: str, **_entorno: str) -> Any:
        if argumentos[-1] == "MERGE_HEAD":
            return (0 if self.mezcla_a_medias else 128), ""
        self.hechas.append(argumentos)
        codigos = self.codigos.get(argumentos[0], [0])
        return (codigos.pop(0) if len(codigos) > 1 else codigos[0]), self.dicho.get(argumentos[0], "motivo")

    @property
    def nombres(self) -> List[str]:
        return [orden[0] for orden in self.hechas]


@pytest.fixture
def git(monkeypatch) -> _Git:
    falso = _Git()
    monkeypatch.setattr(pg, "_git", falso)
    return falso


SHA = "0123456789abcdef0123456789abcdef01234567"


def _git_que_sube(git: _Git, parte: Path) -> List[Path]:
    """Lo que contesta git cuando todo va bien, y un resultado que subir."""
    git.dicho.update({"hash-object": SHA, "write-tree": SHA, "commit-tree": SHA, "rev-parse": "origin/main",
                      "diff": "resultado_prueba_global/resultado_%s_01.txt" % pg.SISTEMA,
                      "ls-tree": "100644 blob %s\tresultado_prueba_global/%s" % (SHA, parte.name)})
    parte.write_text("resultado", encoding="utf-8")
    return [parte]


def test_solo_se_sube_el_resultado_y_sin_forzar(git, tmp_path):
    """El repositorio es publico: ni la rama ni la carpeta van con el, solo un commit con esos ficheros."""
    nombre = "resultado_%s_01.txt" % pg.SISTEMA
    assert pg.subir(_git_que_sube(git, tmp_path / nombre)) is True
    assert git.hechas[-1] == ("push", "origin", SHA + ":refs/heads/main")
    puesto = next(orden for orden in git.hechas if orden[0] == "update-index")
    assert puesto[-1] == "100644,%s,resultado_prueba_global/%s" % (SHA, nombre)
    assert not {"add", "commit", "merge", "stash"} & set(git.nombres)
    assert not any("--force" in orden for orden in git.hechas)


def test_si_github_va_por_delante_se_prepara_encima_y_se_vuelve_a_subir(git, tmp_path):
    git.codigos["push"] = [1, 0]
    assert pg.subir(_git_que_sube(git, tmp_path / "a.txt")) is True
    assert git.nombres.count("fetch") == git.nombres.count("commit-tree") == git.nombres.count("push") == 2


def test_un_resultado_que_no_ha_llegado_no_se_da_por_subido(git, tmp_path, capsys):
    git.codigos["push"] = [1]
    assert pg.subir(_git_que_sube(git, tmp_path / "a.txt")) is False
    assert git.nombres.count("push") == 3
    assert "motivo" in capsys.readouterr().out


@pytest.mark.parametrize("falla, dice", [
    ("commit-tree", ""), ("commit-tree", "fatal: no hay identidad"), ("rev-parse", ""),
    ("diff", "main.py\nresultado_prueba_global/resultado_%s_01.txt" % pg.SISTEMA), ("ls-tree", ""),
])
def test_si_el_commit_no_es_solo_el_resultado_no_se_llega_a_subir(git, tmp_path, falla, dice):
    """Sin commit, ``git push origin :refs/heads/main`` borraria la rama; con otros ficheros, los quitaria de GitHub.
    Y uno que no lleva el resultado se dio una vez por bueno: solo quitaba el anterior."""
    partes = _git_que_sube(git, tmp_path / "a.txt")
    git.dicho[falla] = dice
    assert pg.subir(partes) is False
    assert "push" not in git.nombres


@pytest.fixture
def clon(tmp_path, monkeypatch) -> Path:
    """Un proyecto con git de verdad y su GitHub al lado. git viene como en Windows: cambia los finales de linea y avisa."""
    proyecto = tmp_path / "clon"
    (proyecto / "resultado_prueba_global").mkdir(parents=True)
    (proyecto / "main.py").write_text("print(1)\n", encoding="utf-8")
    (proyecto / "resultado_prueba_global" / ("resultado_%s_01.txt" % pg.SISTEMA)).write_text("el de antes\n", encoding="utf-8")
    for orden in ("init -q --bare ../github.git", "init -q -b main", "config user.name prueba",
                  "config user.email prueba@example.com", "config core.autocrlf true", "add -A", "commit -q -m inicio",
                  "remote add origin ../github.git", "push -q -u origin main"):
        subprocess.run(["git", *orden.split()], cwd=proyecto, check=True, capture_output=True)
    monkeypatch.setattr(pg, "RAIZ", proyecto)
    monkeypatch.setattr(pg, "CARPETA", proyecto / "resultado_prueba_global")
    monkeypatch.setattr(pg, "TRABAJO", proyecto / "resultado_prueba_global" / "_trabajo")
    return proyecto


def _en_github(clon: Path) -> str:
    ruta = "main:resultado_prueba_global/resultado_%s_01.txt" % pg.SISTEMA
    return subprocess.run(["git", "show", ruta], cwd=clon.parent / "github.git", capture_output=True, text=True).stdout


def test_el_resultado_llega_aunque_git_avise_de_los_finales_de_linea(clon, capsys):
    """El aviso se tomaba por parte del identificador: se subia un commit que solo borraba el resultado anterior."""
    prueba = pg.Prueba(empezada="2026-12-26 10:00", trabajo=pg.TRABAJO)
    prueba.guardar()

    assert pg._entregar(pg._escribir_resultado(prueba), pg.TRABAJO) is True

    assert "Empezada: 2026-12-26 10:00" in _en_github(clon)
    assert "SUBIDO A GITHUB" in capsys.readouterr().out
    assert [f.name for f in pg.CARPETA.iterdir()] == ["resultado_%s_01.txt" % pg.SISTEMA]


def test_el_resultado_que_se_perdio_se_rescata_del_almacen_de_git(clon, monkeypatch):
    monkeypatch.setattr(pg, "ES_WINDOWS", True)
    monkeypatch.setattr(pg, "_atar_en_windows", lambda _proceso: None)
    assert pg._rescatar() is False  # con un resultado en su carpeta no hay nada que rescatar
    for vez, empezada in enumerate(("2026-12-25 16:45", "2026-12-25 18:40")):
        suelto = clon.parent / ("%d.txt" % vez)
        suelto.write_text("%s\nEmpezada: %s\n" % (pg.CABECERA, empezada), encoding="utf-8")
        subprocess.run(["git", "hash-object", "-w", str(suelto)], cwd=clon, check=True, capture_output=True)
    next(pg.CARPETA.iterdir()).unlink()

    assert pg._rescatar() is True

    assert pg._entregar(sorted(pg.TRABAJO.iterdir()), pg.TRABAJO) is True
    assert _en_github(clon) == pg.CABECERA + "\nEmpezada: 2026-12-25 18:40\n"


def test_lo_que_estorba_para_actualizar_se_guarda_aparte(git):
    git.codigos.update({"merge": [1, 0, 0], "diff": [1]})
    assert pg._traer_lo_nuevo() is True
    assert git.nombres == ["fetch", "rev-parse", "merge", "merge", "diff", "stash", "merge"]


@pytest.mark.parametrize("codigos, nombres", [
    ({"fetch": [1]}, ["fetch"]),  # sin red
    ({"rev-parse": [128]}, ["fetch", "rev-parse"]),  # rama que no esta en GitHub
    ({"merge": [1]}, ["fetch", "rev-parse", "merge", "merge", "diff"]),  # choca, y no por cambios sin guardar
])
def test_si_no_se_puede_actualizar_no_se_aparta_nada(git, codigos, nombres):
    git.codigos.update(codigos)
    assert pg._traer_lo_nuevo() is False
    assert git.nombres == nombres


def test_una_mezcla_del_usuario_a_medias_no_se_deshace(git):
    git.mezcla_a_medias = True
    assert pg._traer_lo_nuevo() is False
    assert "merge" not in git.nombres and "stash" not in git.nombres
