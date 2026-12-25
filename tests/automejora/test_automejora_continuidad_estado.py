# -*- coding: ascii -*-
"""
Continuidad del ciclo de automejora: puntero y operacion persistente (19.2, 19.3, 19.5, 20.14).

Texto y ficheros en ``tmp_path``: el puntero se lee y se escribe cambiando
solo sus cuatro lineas, sus transiciones son las de las reglas del proyecto,
la operacion se guarda entera y sin quedar a medias, la maquina de estados
rechaza lo que no esta permitido, nunca hay dos prompts enviados a la vez y el
cerrojo solo lo tiene un proceso. No se toca ``mejora/`` ni ``data/``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.automejora import operacion
from src.automejora.puntero import (
    BLOCKED,
    IN_PROGRESS,
    NO_UNIT,
    PENDING,
    Pointer,
    PointerError,
    begin,
    block,
    close,
    phase_of,
    read_pointer,
    write_pointer,
)

RAIZ = Path(__file__).resolve().parents[2]
FICHERO = (
    "ESTADO PERSISTENTE ACTUAL\n"
    "CURRENT_PHASE: 3.8\n"
    "CURRENT_WORK_UNIT: 3.8.6.13.2\n"
    "CURRENT_WORK_STATUS: PENDIENTE\n"
    "LAST_COMPLETED_UNIT: 3.8.6.13.1\n"
    "\n"
    "# PROMPT PRINCIPAL\n"
    "CURRENT_WORK_UNIT: esto es texto de mas abajo, no el puntero\n"
)
PUNTERO = Pointer("3.8", "3.8.6.13.2", PENDING, "3.8.6.13.1")


# ---------------------------------------------------------------------------
# Puntero
# ---------------------------------------------------------------------------


def test_se_leen_los_cuatro_campos_del_primer_bloque():
    assert read_pointer(FICHERO) == PUNTERO


def test_el_puntero_real_del_proyecto_se_puede_leer():
    puntero = read_pointer((RAIZ / "mejora" / "prompt_mejoraActual.txt").read_text(encoding="utf-8"))

    assert puntero.unit and puntero.status in (PENDING, IN_PROGRESS, BLOCKED)


@pytest.mark.parametrize("texto", [
    FICHERO.replace("CURRENT_PHASE: 3.8\n", ""),                                   # falta un campo
    FICHERO.replace("CURRENT_PHASE: 3.8\n", "CURRENT_PHASE: 3.8\nCURRENT_PHASE: 4\n"),  # repetido
    FICHERO.replace("PENDIENTE", "IMPLEMENTADA"),                                  # estado que no existe
    FICHERO.replace("3.8.6.13.2", "la siguiente"),                                 # unidad que no es un id
    "",
])
def test_un_puntero_mal_formado_no_se_adivina(texto):
    with pytest.raises(PointerError):
        read_pointer(texto)


def test_escribir_cambia_solo_las_cuatro_lineas_y_se_relee_igual():
    nuevo = Pointer("3.8", "3.8.6.13.3", PENDING, "3.8.6.13.2")

    escrito = write_pointer(FICHERO, nuevo)

    assert read_pointer(escrito) == nuevo
    antes, despues = FICHERO.split("\n"), escrito.split("\n")
    assert len(antes) == len(despues)
    assert [i for i, (a, b) in enumerate(zip(antes, despues)) if a != b] == [2, 4]


def test_escribir_conserva_los_finales_de_linea_de_windows():
    escrito = write_pointer(FICHERO.replace("\n", "\r\n"), begin(PUNTERO))

    assert "CURRENT_WORK_STATUS: EN PROCESO\r\n" in escrito
    assert escrito.count("\r\n") == FICHERO.count("\n")


def test_empezar_reanudar_cerrar_y_bloquear():
    en_proceso = begin(PUNTERO)

    assert en_proceso == Pointer("3.8", "3.8.6.13.2", IN_PROGRESS, "3.8.6.13.1")
    assert begin(en_proceso) == en_proceso  # reanudar es la misma hoja
    assert close(en_proceso, "3.8.6.13.3") == Pointer("3.8", "3.8.6.13.3", PENDING, "3.8.6.13.2")
    assert close(en_proceso, "4.1") == Pointer("4", "4.1", PENDING, "3.8.6.13.2")
    assert close(en_proceso, None) == Pointer(NO_UNIT, NO_UNIT, PENDING, "3.8.6.13.2")
    bloqueada = block(en_proceso)
    assert bloqueada == Pointer("3.8", "3.8.6.13.2", BLOCKED, "3.8.6.13.1")
    assert begin(bloqueada) == en_proceso


@pytest.mark.parametrize("accion", [
    lambda: close(PUNTERO, "3.8.6.13.3"),                # cerrar sin haber empezado
    lambda: block(PUNTERO),
    lambda: close(begin(PUNTERO), "3.8.6.13.2"),         # la siguiente no puede ser la misma
    lambda: close(begin(PUNTERO), "la que toque"),
    lambda: begin(Pointer(NO_UNIT, NO_UNIT, PENDING, "22.13")),
])
def test_una_transicion_que_no_esta_permitida_lanza(accion):
    with pytest.raises(PointerError):
        accion()


@pytest.mark.parametrize("unidad, fase", [("3.8.6.13.2", "3.8"), ("19.1", "19"), ("19.1.2", "19.1"), (NO_UNIT, NO_UNIT)])
def test_la_fase_sale_de_la_unidad(unidad, fase):
    assert phase_of(unidad) == fase


# ---------------------------------------------------------------------------
# Operacion: guardar, cargar y maquina de estados
# ---------------------------------------------------------------------------


def _operacion() -> Dict[str, Any]:
    return operacion.new_operation("anade un modo oscuro", PUNTERO, pid=111, stamp="20261225T040000")


def _paquete(*dependencias: List[str]) -> Dict[str, Any]:
    return {"prompts": [{"id": f"P{n}", "depende_de": list(deps)} for n, deps in enumerate(dependencias, 1)]}


def test_una_operacion_nueva_empieza_lista_y_recuerda_el_puntero():
    nueva = _operacion()

    assert (nueva["estado"], nueva["paso"], nueva["modo"]) == (operacion.READY, "solicitud", "hoja_activa")
    assert nueva["puntero_inicial"]["unit"] == "3.8.6.13.2"
    assert nueva["id"].startswith("mej-20261225T040000-")
    assert operacion.is_active(nueva) is True
    sin_hoja = operacion.new_operation("x y z", Pointer(NO_UNIT, NO_UNIT, PENDING, "22.13"), 1, "s")
    assert sin_hoja["modo"] == "unidades_nuevas"


def test_guardar_y_cargar_devuelve_la_misma_operacion(tmp_path):
    ruta = tmp_path / "automejora" / "operacion.json"
    guardada = _operacion()

    operacion.save(ruta, guardada)

    assert operacion.load(ruta) == guardada
    assert operacion.load(tmp_path / "no_esta.json") is None
    assert [p.name for p in ruta.parent.iterdir()] == ["operacion.json"]  # sin temporales


def test_un_fallo_al_guardar_no_deja_el_fichero_a_medias(tmp_path, monkeypatch):
    ruta = tmp_path / "operacion.json"
    original = _operacion()
    operacion.save(ruta, original)
    contenido = ruta.read_text(encoding="utf-8")

    def falla(origen: Any, destino: Any) -> None:
        raise OSError("disco lleno")

    monkeypatch.setattr(os, "replace", falla)
    with pytest.raises(OSError, match="disco lleno"):
        operacion.save(ruta, dict(original, causa="otra cosa"))

    assert ruta.read_text(encoding="utf-8") == contenido
    assert [p.name for p in tmp_path.iterdir()] == ["operacion.json"]


@pytest.mark.parametrize("contenido", ["{ esto no es json", json.dumps({"schema": 99}), json.dumps(["lista"])])
def test_una_operacion_ilegible_se_aparta_y_no_se_sigue(tmp_path, contenido):
    ruta = tmp_path / "operacion.json"
    ruta.write_text(contenido, encoding="utf-8")

    with pytest.raises(operacion.OperationCorrupt):
        operacion.load(ruta)

    copias = [p for p in tmp_path.iterdir() if p.name.startswith("operacion.json.corrupto-")]
    assert len(copias) == 1
    assert copias[0].read_text(encoding="utf-8") == contenido
    assert operacion.load(ruta) is None  # la siguiente orden ya puede empezar otra


def test_si_en_ese_momento_no_se_puede_leer_no_se_aparta(tmp_path, monkeypatch):
    """Un antivirus que la mira un instante no la estropea: apartarla perderia la mejora."""
    ruta = tmp_path / "operacion.json"
    operacion.save(ruta, _operacion())
    monkeypatch.setattr(Path, "read_text", lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError("ocupado")))

    with pytest.raises(operacion.OperationCorrupt, match="no puedo leer"):
        operacion.load(ruta)

    assert [p.name for p in tmp_path.iterdir()] == ["operacion.json"]


def test_solo_valen_las_transiciones_de_la_maquina():
    op = _operacion()

    operacion.transition(op, operacion.EXECUTING)
    operacion.transition(op, operacion.ERROR)
    operacion.transition(op, operacion.READY)
    operacion.transition(op, operacion.EXECUTING)
    operacion.transition(op, operacion.COMPLETED)
    operacion.transition(op, operacion.READY)

    assert op["estado"] == operacion.READY


@pytest.mark.parametrize("desde, hasta", [
    (operacion.READY, operacion.COMPLETED), (operacion.READY, operacion.ERROR), (operacion.READY, operacion.READY),
    (operacion.EXECUTING, operacion.EXECUTING), (operacion.EXECUTING, operacion.READY),
    (operacion.COMPLETED, operacion.EXECUTING), (operacion.ERROR, operacion.COMPLETED),
    (operacion.READY, "OTRO"),
])
def test_una_transicion_invalida_lanza_y_no_cambia_nada(desde, hasta):
    op = dict(_operacion(), estado=desde)

    with pytest.raises(operacion.InvalidTransition):
        operacion.transition(op, hasta)
    assert op["estado"] == desde


def test_una_operacion_cerrada_o_cancelada_ya_no_esta_activa():
    for paso in operacion.TERMINAL_STEPS:
        assert operacion.is_active(dict(_operacion(), paso=paso)) is False
    assert operacion.is_active(None) is False


# ---------------------------------------------------------------------------
# Cola: un prompt cada vez y en orden
# ---------------------------------------------------------------------------


def _con_cola(*dependencias: List[str]) -> Dict[str, Any]:
    op = _operacion()
    op["prompts"] = operacion.queue_items(_paquete(*dependencias), ["3.8.6.13.2"] * len(dependencias))
    return op


def test_la_cola_respeta_el_orden_y_las_dependencias():
    op = _con_cola([], ["P1"], ["P1", "P2"])
    cola = op["prompts"]

    assert [(item["id"], item["estado"], item["unidad"]) for item in cola] == [
        ("P1", "EN_COLA", "3.8.6.13.2"), ("P2", "EN_COLA", "3.8.6.13.2"), ("P3", "EN_COLA", "3.8.6.13.2")]
    assert operacion.next_dispatchable(op)["id"] == "P1"
    cola[0]["estado"] = operacion.CLOSED
    assert operacion.next_dispatchable(op)["id"] == "P2"
    cola[1]["estado"] = operacion.CLOSED
    assert operacion.next_dispatchable(op)["id"] == "P3"
    cola[2]["estado"] = operacion.CLOSED
    assert operacion.next_dispatchable(op) is None


@pytest.mark.parametrize("estado_del_primero", [operacion.SENT, operacion.COLLECTED])
def test_con_un_prompt_enviado_o_recogido_no_se_envia_otro(estado_del_primero):
    op = _con_cola([], [])
    op["prompts"][0]["estado"] = estado_del_primero

    assert operacion.next_dispatchable(op) is None


def test_fuera_de_ready_no_se_despacha_nada():
    op = _con_cola([])
    operacion.transition(op, operacion.EXECUTING)

    assert operacion.next_dispatchable(op) is None


def test_un_prompt_bloqueado_detiene_a_los_que_dependen_de_el_y_no_a_los_demas():
    op = _con_cola([], ["P1"], [])
    op["prompts"][0]["estado"] = operacion.ITEM_BLOCKED

    assert operacion.next_dispatchable(op)["id"] == "P3"
    op["prompts"][2]["estado"] = operacion.CLOSED
    assert operacion.next_dispatchable(op) is None


def test_hace_falta_una_unidad_por_prompt():
    with pytest.raises(ValueError):
        operacion.queue_items(_paquete([], []), ["3.8.6.13.2"])


def test_el_identificador_de_envio_cambia_con_cada_intento():
    op = _con_cola([])
    item = op["prompts"][0]

    primero = operacion.send_id(op, item)
    item["intentos"] = 1

    assert primero == op["id"] + "-P1-1"
    assert operacion.send_id(op, item) == op["id"] + "-P1-2"


@pytest.mark.parametrize("causa, intentos, decision", [
    (None, 0, operacion.CONTINUE),
    ("tests_fallidos", 0, operacion.RETRY),   # primer envio fallido: se repite una vez
    ("timeout", 0, operacion.RETRY),
    ("timeout", 1, operacion.STOP),            # ya se repitio: tope de dos envios
    ("copia_cambiada", 0, operacion.RETRY),
    ("violacion", 0, operacion.STOP),
    ("proyecto_cambiado", 0, operacion.STOP),
    ("autorizacion_denegada", 0, operacion.STOP),
    ("cancelado", 0, operacion.STOP),
])
def test_que_se_hace_tras_un_prompt(causa, intentos, decision):
    assert operacion.decide({"intentos": intentos}, causa) == decision


# ---------------------------------------------------------------------------
# Cerrojo: una sola operacion en marcha
# ---------------------------------------------------------------------------


def test_el_cerrojo_lo_tiene_un_solo_proceso_vivo(tmp_path):
    cerrojo = tmp_path / "automejora" / "cerrojo"
    vivos = {111}

    operacion.acquire(cerrojo, 111, vivos.__contains__)
    operacion.acquire(cerrojo, 111, vivos.__contains__)  # el mismo proceso lo vuelve a tomar
    with pytest.raises(operacion.Busy):
        operacion.acquire(cerrojo, 222, vivos.__contains__)

    assert cerrojo.read_text(encoding="ascii") == "111"


def test_el_cerrojo_de_un_proceso_muerto_se_toma(tmp_path):
    cerrojo = tmp_path / "cerrojo"
    operacion.acquire(cerrojo, 111, lambda pid: True)

    operacion.acquire(cerrojo, 222, lambda pid: False)

    assert cerrojo.read_text(encoding="ascii") == "222"


def test_solo_suelta_el_cerrojo_su_dueno(tmp_path):
    cerrojo = tmp_path / "cerrojo"
    operacion.acquire(cerrojo, 111, lambda pid: True)

    operacion.release(cerrojo, 222)
    assert cerrojo.exists()
    operacion.release(cerrojo, 111)
    assert not cerrojo.exists()
    operacion.release(cerrojo, 111)  # soltarlo dos veces no falla
