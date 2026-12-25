# -*- coding: ascii -*-
"""
Argumentos de los comandos ``[CMD: accion(...)]`` que ejecuta ``main.py``.

``Brain.think`` devuelve el comando y ``UnifiedExecutor.process_and_execute``
lo ejecuta. Se comprueba que llegan a la accion registrada: un nombre sin
comillas, una lista posicional y los parametros con nombre que emite el Brain;
y que un argumento que no es un literal ni un texto simple se sigue rechazando.
Tambien el camino de la aclaracion (4.5.7): una accion que pregunta en su
resultado o falla con un error ambiguo deja la solicitud en el canal, se dice la
pregunta y la respuesta repite la accion con lo elegido.
El registro de acciones se sustituye por uno con acciones que anotan lo que
reciben; el analisis de argumentos y el canal son los de produccion.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from src.brain.clarification import get_clarification_channel
from src.brain.llm import Brain
from src.tools.executor import UnifiedExecutor

PARAMETROS = {
    "app_name": {"type": "str", "required": True},
    "level": {"type": "str", "required": False, "default": None},
    "screen_number": {"type": "int", "required": False, "default": None},
    "choice": {"type": "int", "required": False, "default": None},
}
PREGUNTA = "Hay 2 elementos que coinciden. Cual quieres?"


class _Registro:
    """ActionRegistry reducido a tres acciones que guardan sus parametros.

    ``abrir`` siempre funciona; ``elegir`` pregunta entre dos candidatos hasta
    que recibe ``choice``; ``ambigua`` falla con un error que pide aclaracion
    salvo que el nombre sea exactamente uno de los candidatos.
    """

    ACCIONES = ("abrir", "elegir", "ambigua", "rota", "cerrar")

    def __init__(self) -> None:
        self.recibidos: List[Dict[str, Any]] = []

    def get_action(self, name: str) -> Any:
        if name not in self.ACCIONES:
            return None
        campos: Dict[str, Any] = {"parameters": PARAMETROS, "success_checker": None}
        if name == "cerrar":
            # Puede perder trabajo sin guardar: pide confirmacion.
            campos.update(tags=["aplicacion", "destructive"], description="Cerrar una aplicacion")
        return type("Info", (), campos)()

    def validate_action(self, name: str, parameters: Dict[str, Any]) -> bool:
        del name  # mismas reglas para las tres
        return "app_name" in parameters and all(key in PARAMETROS for key in parameters)

    def execute_action(self, name: str, parameters: Dict[str, Any]) -> Any:
        self.recibidos.append(dict(parameters))
        if name == "elegir" and parameters.get("choice") is None:
            return {"success": False, "question": PREGUNTA,
                    "candidates": [{"name": "Lucia"}, {"name": "Lucia"}]}
        if name == "ambigua" and parameters["app_name"] not in ("Visual Studio Code", "Visual Studio 2022"):
            error = RuntimeError("La aplicacion es ambigua")
            setattr(error, "operation_error", SimpleNamespace(
                needs_clarification=True, code="ambiguous",
                candidates=["Visual Studio Code", "Visual Studio 2022"]))
            raise error
        if name == "rota":
            raise RuntimeError("no hay ventana")
        return "hecho"


@pytest.fixture(autouse=True)
def canal():
    """El canal de produccion es unico: ningun test deja una solicitud pendiente."""
    get_clarification_channel().cancel_pending("inicio de test")
    yield get_clarification_channel()
    get_clarification_channel().cancel_pending("fin de test")


@pytest.fixture
def ejecutor():
    fachada = UnifiedExecutor.__new__(UnifiedExecutor)  # sin el registro global
    fachada.registry = _Registro()
    fachada.command_history = []
    fachada.state = {}
    return fachada


@pytest.mark.parametrize("comando, esperado", [
    ("[CMD: abrir(Chrome)]", {"app_name": "Chrome"}),
    ("[CMD: abrir(Bloc de notas)]", {"app_name": "Bloc de notas"}),
    ("[CMD: abrir('Bloc de notas')]", {"app_name": "Bloc de notas"}),
    ("[CMD: abrir(Visual Studio Code, amplia, 2)]",
     {"app_name": "Visual Studio Code", "level": "amplia", "screen_number": 2}),
    ("[CMD: abrir({'app_name': 'Spotify', 'screen_number': 2})]", {"app_name": "Spotify", "screen_number": 2}),
])
def test_los_argumentos_llegan_a_la_accion(ejecutor, comando, esperado):
    assert ejecutor.process_and_execute(comando) == "hecho"
    assert ejecutor.registry.recibidos == [esperado]


@pytest.mark.parametrize("argumentos", ["__import__('os')", "Chrome; rm", "a,,b", "abrir(otro)"])
def test_un_argumento_que_no_es_literal_ni_texto_simple_se_rechaza(ejecutor, argumentos):
    with pytest.raises(ValueError, match="Argumentos no validos"):
        ejecutor._parse_args(argumentos)
    assert ejecutor.registry.recibidos == []


def test_un_diccionario_con_claves_que_no_son_parametros_es_un_argumento_posicional(ejecutor):
    assert UnifiedExecutor._args_to_dict(({"otra": 1},), PARAMETROS) == {"app_name": {"otra": 1}}


@pytest.mark.parametrize("parametros, esperado", [
    ({}, "[CMD: abrir]"),
    (None, "[CMD: abrir]"),
    ({"app_name": "Bloc de notas", "level": None}, "[CMD: abrir({'app_name': 'Bloc de notas'})]"),
    ({"app_name": "x)]"}, "[CMD: abrir]"),
])
def test_el_brain_escribe_el_comando_con_sus_parametros(parametros, esperado):
    assert Brain._command_text("abrir", parametros) == esperado


def test_lo_que_escribe_el_brain_lo_entiende_el_ejecutor(ejecutor):
    comando = Brain._command_text("abrir", {"app_name": "L'Appli (beta)", "level": "amplia", "screen_number": None})

    assert ejecutor.process_and_execute(comando) == "hecho"
    assert ejecutor.registry.recibidos == [{"app_name": "L'Appli (beta)", "level": "amplia"}]


# ---------------------------------------------------------------------------
# Aclaracion: la accion pregunta, se dice la pregunta y la respuesta la reanuda
# ---------------------------------------------------------------------------


def test_una_accion_que_pregunta_deja_la_solicitud_y_la_respuesta_la_repite_con_el_numero(ejecutor, canal):
    brain = Brain.__new__(Brain)  # sin __init__: no carga el LLM

    dicho = ejecutor.process_and_execute("[CMD: elegir({'app_name': 'Chat'})]")
    comando, _ = brain._clarification_step("la segunda")
    final = ejecutor.process_and_execute(comando)

    assert dicho == PREGUNTA
    assert comando == "[CMD: elegir({'app_name': 'Chat', 'choice': 2})]"
    assert final == "hecho"
    assert ejecutor.registry.recibidos == [{"app_name": "Chat"}, {"app_name": "Chat", "choice": 2}]
    assert not canal.has_pending


def test_un_error_ambiguo_pregunta_y_la_respuesta_repite_con_el_nombre_elegido(ejecutor, canal):
    brain = Brain.__new__(Brain)

    dicho = ejecutor.process_and_execute("[CMD: ambigua(code)]")
    comando, _ = brain._clarification_step("el segundo")
    final = ejecutor.process_and_execute(comando)

    assert dicho == "Te refieres a Visual Studio Code o Visual Studio 2022?"
    assert comando == "[CMD: ambigua({'app_name': 'Visual Studio 2022'})]"
    assert final == "hecho"
    assert ejecutor.registry.recibidos[-1] == {"app_name": "Visual Studio 2022"}


def test_un_error_sin_candidatos_se_dice_como_error_y_no_deja_nada_pendiente(ejecutor, canal):
    assert ejecutor.process_and_execute("[CMD: rota(Chat)]") == "Error en la ejecuci\u00f3n: no hay ventana"
    assert not canal.has_pending


# ---------------------------------------------------------------------------
# Confirmacion: una accion destructiva no se ejecuta hasta que se acepta (11.7)
# ---------------------------------------------------------------------------

CONFIRMACION = "Cerrar una aplicacion: Bloc de notas. Se puede perder lo que no est\u00e9 guardado. \u00bfLo hago?"


def test_una_accion_destructiva_pregunta_antes_y_solo_se_ejecuta_al_aceptar(ejecutor, canal):
    brain = Brain.__new__(Brain)

    dicho = ejecutor.process_and_execute("[CMD: cerrar(Bloc de notas)]")
    ejecutado_antes_de_aceptar = list(ejecutor.registry.recibidos)
    comando, _ = brain._clarification_step("s\u00ed")
    final = ejecutor.process_and_execute(comando)

    assert dicho == CONFIRMACION
    assert ejecutado_antes_de_aceptar == []
    assert comando == "[CMD: cerrar({'app_name': 'Bloc de notas'})]"
    assert final == "hecho"
    assert ejecutor.registry.recibidos == [{"app_name": "Bloc de notas"}]
    assert not canal.has_pending


def test_la_pregunta_no_lleva_el_texto_entero_que_se_va_a_guardar(ejecutor, canal):
    """Con todo el contenido, la pregunta caducaba antes de terminar de decirse."""
    dicho = ejecutor.process_and_execute("[CMD: cerrar(%r)]" % ("palabra " * 200).strip())

    assert canal.has_pending
    assert dicho.startswith("Cerrar una aplicacion: palabra") and len(dicho) < 200


def test_un_comando_mal_escrito_se_dice_y_no_se_ejecuta(ejecutor, canal):
    """Sin comillas y tan largo no se sabe que quiere decir: antes salia como una excepcion."""
    dicho = ejecutor.process_and_execute("[CMD: cerrar(%s)]" % ("palabra " * 200).strip())

    assert dicho == "Error en la ejecuci\u00f3n: el comando no est\u00e1 bien escrito."
    assert (ejecutor.registry.recibidos, canal.has_pending) == ([], False)


def test_la_confirmacion_vale_para_una_vez_repetir_la_accion_vuelve_a_preguntar(ejecutor, canal):
    brain = Brain.__new__(Brain)
    ejecutor.process_and_execute("[CMD: cerrar(Bloc de notas)]")
    comando, _ = brain._clarification_step("vale")
    ejecutor.process_and_execute(comando)

    repetido = ejecutor.process_and_execute(comando)

    assert repetido == CONFIRMACION
    assert ejecutor.registry.recibidos == [{"app_name": "Bloc de notas"}]  # una sola ejecucion
    assert canal.has_pending


def test_si_el_usuario_dice_que_no_la_accion_destructiva_no_se_ejecuta(ejecutor, canal):
    brain = Brain.__new__(Brain)
    ejecutor.process_and_execute("[CMD: cerrar(Bloc de notas)]")

    respuesta, _ = brain._clarification_step("no")

    assert respuesta and "[CMD:" not in respuesta
    assert ejecutor.registry.recibidos == []
    assert not canal.has_pending
    # Y sin haber aceptado, el mismo comando vuelve a preguntar en vez de ejecutarse.
    assert ejecutor.process_and_execute("[CMD: cerrar(Bloc de notas)]") == CONFIRMACION
    assert ejecutor.registry.recibidos == []


def test_aceptar_una_accion_no_deja_pasar_otra_distinta(ejecutor, canal):
    brain = Brain.__new__(Brain)
    ejecutor.process_and_execute("[CMD: cerrar(Bloc de notas)]")
    aceptado, _ = brain._clarification_step("s\u00ed")

    otra = ejecutor.process_and_execute("[CMD: cerrar(Calculadora)]")

    assert otra == "Cerrar una aplicacion: Calculadora. Se puede perder lo que no est\u00e9 guardado. \u00bfLo hago?"
    assert ejecutor.registry.recibidos == []
    # La que si se acepto sigue valiendo para su unica ejecucion.
    assert ejecutor.process_and_execute(aceptado) == "hecho"
    assert ejecutor.registry.recibidos == [{"app_name": "Bloc de notas"}]


def test_una_accion_sin_etiqueta_destructiva_no_pregunta(ejecutor, canal):
    assert ejecutor.process_and_execute("[CMD: abrir(Bloc de notas)]") == "hecho"
    assert not canal.has_pending
