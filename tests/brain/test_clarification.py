# -*- coding: ascii -*-
"""
Canal unico de aclaracion y confirmacion (4.5.7) y su uso desde el Brain.

Comprueba la interpretacion de la respuesta por palabras completas ("sigue" no
es "si"), la eleccion por nombre u ordinal, "no, Spotify", el rechazo, la
cancelacion, la caducidad, los reintentos, que una solicitud no se resuelve dos
veces, las solicitudes que salen del resultado o del error de una accion y el
comando con el que el Brain reanuda la accion. No ejecuta ninguna accion.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List

import pytest

from src.brain.clarification import (
    DEFAULT_TTL_SECONDS,
    OUTCOME_MESSAGES,
    ClarificationChannel,
    ClarificationRequest,
    ask_after_action,
    clarification_from_action_error,
    clarification_from_action_result,
    get_clarification_channel,
    interpret_answer,
    is_affirmative,
)

APLICACIONES = ["Visual Studio", "Visual Studio Code", "Spotify"]


def _aclaracion(candidatos: List[str], **resume: Any) -> ClarificationRequest:
    return ClarificationRequest(
        kind="clarification", reason="varios candidatos", question="Cual?", candidates=list(candidatos),
        resume=resume,
    )


def _confirmacion(**resume: Any) -> ClarificationRequest:
    return ClarificationRequest(kind="confirmation", reason="prueba", question="Seguro?", resume=resume)


@pytest.fixture(autouse=True)
def canal_global_limpio():
    """El canal de produccion es unico: ningun test deja una solicitud pendiente."""
    get_clarification_channel().cancel_pending("inicio de test")
    yield get_clarification_channel()
    get_clarification_channel().cancel_pending("fin de test")


# ---------------------------------------------------------------------------
# Interpretacion de la respuesta
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("texto, acepta", [
    ("s\u00ed", True), ("S\u00ed, hazlo", True), ("vale", True), ("ok dale", True),
    ("sigue", False), ("m\u00fasica", False), ("no", False), ("no, vale", False), ("", False), (None, False),
])
def test_aceptar_es_por_palabras_completas(texto, acepta):
    assert is_affirmative(texto) is acepta


@pytest.mark.parametrize("texto, tipo, correccion", [
    ("S\u00ed, hazlo", "accept", ""),
    ("sigue", "ambiguous", ""),
    ("no", "reject", ""),
    ("no, Spotify", "correction", "spotify"),
    ("no gracias", "correction", "gracias"),
    ("si no", "ambiguous", ""),
    ("cancela", "cancel", ""),
    ("", "silence", ""),
    ("pon la musica de ayer", "new_request", ""),
    # Una orden corta tambien es una orden; un verbo solo puede ser un si.
    ("abre Chrome", "new_request", ""),
    ("no, abre Chrome", "new_request", "abre Chrome"),
    ("No, mejor escribe Ma\u00f1ana voy", "new_request", "escribe Ma\u00f1ana voy"),
    ("cierra", "ambiguous", ""),
    ("mejor abre YouTube", "new_request", "abre YouTube"),
    ("cierra ese", "ambiguous", ""),
])
def test_respuesta_a_una_confirmacion(texto, tipo, correccion):
    respuesta = interpret_answer(_confirmacion(), texto)

    assert respuesta.kind == tipo
    assert respuesta.correction == correccion


@pytest.mark.parametrize("texto, tipo, elegido", [
    ("visual studio code", "choice", "Visual Studio Code"),
    ("el visual studio", "choice", "Visual Studio"),
    ("la segunda", "choice", "Visual Studio Code"),
    ("el tercero", "choice", "Spotify"),
    ("no, spotify", "choice", "Spotify"),
    ("no, la primera", "choice", "Visual Studio"),
    ("spotify no", "ambiguous", None),
    ("visual studio y spotify", "ambiguous", None),
    ("la sexta", "ambiguous", None),
    ("no", "reject", None),
    ("olvidalo", "cancel", None),
    ("abre spotify", "choice", "Spotify"),
    ("abre discord", "new_request", None),
    ("no, abre discord", "new_request", None),
    ("la ultima", "choice", "Spotify"),
    ("no, mejor la segunda", "choice", "Visual Studio Code"),
    # Rechazar no es elegir, aunque se nombre el candidato o la frase lleve un ordinal.
    ("no, ninguno de los dos", "reject", None),
    ("ninguno", "reject", None),
    ("no quiero spotify", "ambiguous", None),
    ("no, el 2 no", "ambiguous", None),
    # Hablan de los candidatos: no son una orden nueva.
    ("abre el otro", "ambiguous", None),
    ("abre visual", "ambiguous", None),
])
def test_respuesta_a_una_aclaracion(texto, tipo, elegido):
    respuesta = interpret_answer(_aclaracion(APLICACIONES), texto)

    assert respuesta.kind == tipo
    assert respuesta.choice == elegido


def test_un_numero_dentro_del_nombre_no_elige_ademas_por_ordinal():
    respuesta = interpret_answer(_aclaracion(["TeamSpeak 3 Client", "Discord", "Steam"]), "teamspeak 3 client")

    assert (respuesta.kind, respuesta.choice) == ("choice", "TeamSpeak 3 Client")


def test_un_no_que_forma_parte_del_nombre_no_es_un_rechazo():
    respuesta = interpret_answer(_aclaracion(["No Man's Sky", "Sky"]), "no man's sky")

    assert (respuesta.kind, respuesta.choice) == ("choice", "No Man's Sky")


def test_el_quinto_candidato_se_puede_elegir_por_ordinal():
    respuesta = interpret_answer(_aclaracion(["a1", "b2", "c3", "d4", "e5"]), "la quinta")

    assert respuesta.choice == "e5"


# ---------------------------------------------------------------------------
# Canal: una solicitud a la vez, caducidad, reintentos y una sola resolucion
# ---------------------------------------------------------------------------


def _canal(ahora: List[float]) -> ClarificationChannel:
    return ClarificationChannel(clock=lambda: ahora[0])


def test_resuelve_una_vez_y_devuelve_con_que_reanudar():
    canal = _canal([100.0])
    canal.ask(_aclaracion(APLICACIONES, action="open_application"))

    resultado = canal.respond("la segunda")

    assert resultado.status == "resolved"
    assert resultado.choice == "Visual Studio Code"
    assert resultado.resume == {"action": "open_application"}
    assert resultado.should_resume
    assert canal.respond("la segunda").status == "no_pending"


def test_una_confirmacion_aceptada_vale_para_una_sola_ejecucion_y_caduca():
    ahora = [1000.0]
    canal = _canal(ahora)

    assert canal.consume_confirmation("cerrar") is False  # nadie la ha aceptado
    canal.ask(_confirmacion(action="cerrar", confirmation_key="cerrar"))
    assert canal.respond("s\u00ed").status == "resolved"
    assert canal.consume_confirmation("otra") is False
    assert canal.consume_confirmation("cerrar") is True
    assert canal.consume_confirmation("cerrar") is False  # ya se gasto

    canal.ask(_confirmacion(action="cerrar", confirmation_key="cerrar"))
    canal.respond("s\u00ed")
    ahora[0] += DEFAULT_TTL_SECONDS + 1  # pasa el tiempo que dura una pregunta
    assert canal.consume_confirmation("cerrar") is False


@pytest.mark.parametrize("respuesta", ["no", "cancela"])
def test_una_confirmacion_rechazada_no_deja_pasar_la_accion(respuesta):
    canal = _canal([1000.0])
    canal.ask(_confirmacion(action="cerrar", confirmation_key="cerrar"))

    canal.respond(respuesta)

    assert canal.consume_confirmation("cerrar") is False


def test_una_solicitud_nueva_reemplaza_a_la_pendiente():
    canal = _canal([100.0])
    primera, segunda = _confirmacion(command="a"), _confirmacion(command="b")
    canal.ask(primera)

    assert canal.ask(segunda) is primera
    assert canal.get_pending() is segunda


def test_caduca_y_no_se_puede_responder_despues():
    ahora = [100.0]
    canal = _canal(ahora)
    canal.ask(_confirmacion(command="a"))
    ahora[0] += DEFAULT_TTL_SECONDS + 1

    assert not canal.has_pending
    assert canal.respond("si").status == "no_pending"


def test_caduca_justo_al_responder():
    ahora = [100.0]
    canal = _canal(ahora)
    canal.ask(_confirmacion(command="a"))
    ahora[0] += DEFAULT_TTL_SECONDS + 1  # nadie consulto el canal entre medias

    assert canal.respond("si").status == "expired"
    assert canal.get_pending() is None


def test_el_plazo_empieza_cuando_se_ha_terminado_de_decir_la_pregunta():
    ahora = [100.0]
    canal = _canal(ahora)
    canal.ask(_confirmacion(command="a"))
    ahora[0] += DEFAULT_TTL_SECONDS + 1  # decirla en voz alta ha tardado mas que el plazo

    canal.restart_clock()

    assert canal.has_pending
    ahora[0] += DEFAULT_TTL_SECONDS + 1
    assert not canal.has_pending
    canal.restart_clock()  # sin ninguna pendiente no hace nada
    assert not canal.has_pending


def test_sin_respuesta_valida_repite_la_pregunta_y_al_segundo_intento_lo_deja():
    canal = _canal([100.0])
    canal.ask(_confirmacion(command="a"))

    primero = canal.respond("")
    segundo = canal.respond("eh")

    assert (primero.status, primero.question) == ("reask", "Seguro?")
    assert segundo.status == "exhausted"
    assert canal.get_pending() is None


@pytest.mark.parametrize("texto, estado", [
    ("no", "rejected"), ("cancela", "cancelled"), ("abre el bloc de notas", "replaced_by_new_request"),
])
def test_rechazar_cancelar_o_pedir_otra_cosa_descarta_la_solicitud(texto, estado):
    canal = _canal([100.0])
    canal.ask(_confirmacion(command="a"))

    assert canal.respond(texto).status == estado
    assert canal.get_pending() is None


def test_no_spotify_devuelve_la_propuesta_del_usuario_y_con_que_reanudar():
    canal = _canal([100.0])
    canal.ask(_confirmacion(span=[1, 2], heard="espotifai"))

    resultado = canal.respond("no, Spotify")

    assert resultado.status == "corrected"
    assert resultado.correction == "spotify"
    assert resultado.resume == {"span": [1, 2], "heard": "espotifai"}
    assert not resultado.should_resume
    assert canal.get_pending() is None


def test_cada_estado_sin_reanudacion_tiene_su_mensaje():
    assert set(OUTCOME_MESSAGES) == {"rejected", "corrected", "cancelled", "exhausted", "expired"}


# ---------------------------------------------------------------------------
# Solicitudes que salen del resultado o del error de una accion
# ---------------------------------------------------------------------------


def _error(candidatos: List[str], pide: bool = True) -> Any:
    return SimpleNamespace(needs_clarification=pide, candidates=candidatos, code="ambiguous")


def test_un_error_ambiguo_pregunta_y_repite_la_accion_con_el_elegido():
    solicitud = clarification_from_action_error(
        "open_application", {}, "app_name",
        _error(["Visual Studio Code", "Visual Studio 2022", "Visual Studio Code"]),
    )

    assert solicitud.kind == "clarification"
    assert solicitud.candidates == ["Visual Studio Code", "Visual Studio 2022"]
    assert solicitud.question == "Te refieres a Visual Studio Code o Visual Studio 2022?"
    assert solicitud.resume == {"action": "open_application", "parameters": {}, "choice_parameter": "app_name"}


@pytest.mark.parametrize("error, parametro", [
    (None, "app_name"),
    (_error(["A", "B"], pide=False), "app_name"),
    (_error(["A", "A"]), "app_name"),
    (_error(["A", "B"]), None),
])
def test_sin_candidatos_entre_los_que_elegir_no_hay_pregunta(error, parametro):
    assert clarification_from_action_error("open_application", {}, parametro, error) is None


def test_un_resultado_con_repetidos_los_numera_y_pide_el_numero():
    parametros = {"app_name": "Chat", "element": "lucia"}
    solicitud = clarification_from_action_result("activar_elemento_aplicacion", parametros, {
        "success": False, "question": "Hay 2 elementos. Cual quieres?", "reason": "2 elementos coinciden",
        "candidates": [{"name": "Lucia", "container": "Contactos"}, {"name": "Lucia", "container": "Contactos"}],
    })

    assert solicitud.candidates == ["Lucia 1", "Lucia 2"]
    assert solicitud.question == "Hay 2 elementos. Cual quieres?"
    assert solicitud.resume == {
        "action": "activar_elemento_aplicacion", "parameters": parametros,
        "choice_parameter": "choice", "choice_index": True,
    }
    assert solicitud.resume["parameters"] is not parametros


def test_un_resultado_que_pide_calibrar_ofrece_calibrar_a_fondo_la_aplicacion():
    parametros = {"app_name": "Chat", "element": "enviar"}
    solicitud = clarification_from_action_result("activar_elemento_aplicacion", parametros, {
        "success": False, "needs_calibration": True, "reason": "Chat no esta calibrada a fondo en este equipo",
    })

    assert solicitud.kind == "confirmation"
    assert solicitud.resume == {"action": "calibrar_aplicacion_profunda", "parameters": {"app_name": "Chat"}}
    assert "Chat" in solicitud.question


def test_sin_el_nombre_de_la_aplicacion_no_se_ofrece_calibrar():
    assert clarification_from_action_result("activar_elemento_aplicacion", {}, {"needs_calibration": True}) is None


def test_un_resultado_que_pide_permiso_para_escribir_es_una_confirmacion():
    parametros = {"app_name": "Chat", "element": "zacarias"}
    solicitud = clarification_from_action_result("activar_elemento_aplicacion", parametros, {
        "success": False, "question": "Lo escribo en el buscador?", "needs_text_permission": True, "candidates": [],
    })

    assert solicitud.kind == "confirmation"
    assert solicitud.resume["parameters"] == {"app_name": "Chat", "element": "zacarias", "allow_text": True}
    assert "allow_text" not in parametros


@pytest.mark.parametrize("resultado", [
    "Aplicacion abierta", None, {"success": True}, {"question": ""}, {"question": "Algo?", "candidates": [{"name": "A"}]},
])
def test_un_resultado_que_no_pregunta_no_deja_nada_pendiente(resultado, canal_global_limpio):
    assert ask_after_action("accion", {}, result=resultado) is None
    assert not canal_global_limpio.has_pending


def test_preguntar_tras_una_accion_deja_la_solicitud_en_el_canal(canal_global_limpio):
    pregunta = ask_after_action("open_application", {}, error=_error(["A", "B"]), choice_parameter="app_name")

    assert pregunta == "Te refieres a A o B?"
    assert canal_global_limpio.get_pending().candidates == ["A", "B"]


# ---------------------------------------------------------------------------
# El Brain reanuda la accion con la respuesta
# ---------------------------------------------------------------------------


@pytest.fixture
def brain():
    from src.brain.llm import Brain

    return Brain.__new__(Brain)  # sin __init__: no carga el LLM ni la memoria


def test_el_brain_repite_la_accion_con_el_numero_del_candidato(brain, canal_global_limpio):
    canal_global_limpio.ask(_aclaracion(
        ["Lucia 1", "Lucia 2"], action="activar_elemento_aplicacion",
        parameters={"app_name": "Chat", "element": "lucia"}, choice_parameter="choice", choice_index=True,
    ))

    respuesta, texto = brain._clarification_step("la segunda")

    assert respuesta == "[CMD: activar_elemento_aplicacion({'app_name': 'Chat', 'element': 'lucia', 'choice': 2})]"
    assert texto == "la segunda"
    assert not canal_global_limpio.has_pending


def test_el_brain_repite_la_accion_con_el_nombre_elegido(brain, canal_global_limpio):
    canal_global_limpio.ask(_aclaracion(
        ["Visual Studio Code", "Visual Studio 2022"], action="open_application", parameters={},
        choice_parameter="app_name",
    ))

    respuesta, _ = brain._clarification_step("el primero")

    assert respuesta == "[CMD: open_application({'app_name': 'Visual Studio Code'})]"


@pytest.mark.parametrize("texto, esperado", [
    ("vale", "[CMD: cerrar_chrome]"),
    ("no", OUTCOME_MESSAGES["rejected"]),
    ("no, Spotify", OUTCOME_MESSAGES["corrected"]),
    ("cancela", OUTCOME_MESSAGES["cancelled"]),
    ("eh", "Seguro?"),
])
def test_el_brain_responde_a_una_confirmacion(brain, canal_global_limpio, texto, esperado):
    canal_global_limpio.ask(_confirmacion(command="[CMD: cerrar_chrome]"))

    assert brain._clarification_step(texto)[0] == esperado


@pytest.mark.parametrize("dicho, orden", [
    ("abre el bloc de notas", "abre el bloc de notas"),
    ("abre Discord", "abre Discord"),
    ("no, abre Discord", "abre Discord"),
])
def test_una_orden_nueva_descarta_la_pregunta_y_sigue_como_frase_normal(brain, canal_global_limpio, dicho, orden):
    canal_global_limpio.ask(_confirmacion(command="[CMD: cerrar_chrome]"))

    assert brain._clarification_step(dicho) == (None, orden)
    assert not canal_global_limpio.has_pending


def test_las_preguntas_de_la_comprension_de_voz_no_las_toca_el_brain(brain, canal_global_limpio):
    solicitud = _confirmacion(span=[1, 2], heard="crom", original_text="abre crom")
    canal_global_limpio.ask(solicitud)

    assert brain._clarification_step("si") == (None, "si")
    assert canal_global_limpio.get_pending() is solicitud


def test_sin_nada_pendiente_el_brain_sigue_con_la_frase(brain):
    assert brain._clarification_step("abre chrome") == (None, "abre chrome")
