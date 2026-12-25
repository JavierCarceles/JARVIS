# -*- coding: ascii -*-
"""
Proveedor del paquete de prompts con un transporte doble (19.7, 19.8, 20.5).

No se hace ninguna llamada de red: el transporte anota la peticion y devuelve
lo que el test le diga. Se comprueba la forma de la peticion (esquema
estricto, sin guardar, sin herramientas), que la clave solo va en la cabecera
y nunca en la respuesta ni en el log, cada fallo con su codigo, que sin
modelo, sin clave o sin presupuesto no se envia nada, y como se confirma el
modo de razonamiento. La forma real del servicio queda por validar.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Tuple

import pytest

from src.automejora import proveedor
from src.automejora.paquete import PACKAGE_SCHEMA

CLAVE = "sk-clave-de-prueba-123456"
AJUSTES = {"proveedor": {"modelo": "modelo-de-prueba", "razonamiento": "medium", "max_tokens_operacion": 1000}}


def _respuesta(texto: str = '{"version": 1}', razonamiento: int = 0, **cambios: Any) -> bytes:
    cuerpo = {
        "status": "completed",
        "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "content": [{"type": "output_text", "text": texto}]},
        ],
        "usage": {"input_tokens": 120, "output_tokens": 80, "output_tokens_details": {"reasoning_tokens": razonamiento}},
    }
    cuerpo.update(cambios)
    return json.dumps(cuerpo).encode("utf-8")


class _Transporte:
    """Anota cada peticion y devuelve, en orden, las respuestas programadas."""

    def __init__(self, *respuestas: Any) -> None:
        self.respuestas = list(respuestas) or [(200, _respuesta())]
        self.peticiones: List[Tuple[str, Dict[str, str], Dict[str, Any], float]] = []

    def __call__(self, url: str, cabeceras: Dict[str, str], cuerpo: bytes, limite: float) -> Tuple[int, bytes]:
        self.peticiones.append((url, cabeceras, json.loads(cuerpo.decode("utf-8")), limite))
        respuesta = self.respuestas.pop(0)
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta


def _pedir(transporte: Any, ajustes: Any = None, gastado: int = 0, clave: Any = CLAVE) -> proveedor.ProviderReply:
    usados = AJUSTES if ajustes is None else ajustes
    return proveedor.request_package("solicitud de prueba", usados, gastado, transporte, clave)


# ---------------------------------------------------------------------------
# La peticion
# ---------------------------------------------------------------------------


def test_la_peticion_lleva_el_esquema_estricto_no_se_guarda_y_no_declara_herramientas():
    transporte = _Transporte()

    respuesta = _pedir(transporte)

    url, cabeceras, cuerpo, _ = transporte.peticiones[0]
    assert url == proveedor.ENDPOINT
    assert url.startswith("https://")
    assert cabeceras["Authorization"] == "Bearer " + CLAVE
    assert (cuerpo["model"], cuerpo["input"], cuerpo["store"]) == ("modelo-de-prueba", "solicitud de prueba", False)
    assert cuerpo["text"]["format"] == {"type": "json_schema", "name": "paquete", "strict": True, "schema": PACKAGE_SCHEMA}
    assert cuerpo["reasoning"] == {"effort": "medium"}
    assert "tools" not in cuerpo
    assert (respuesta.ok, respuesta.text) == (True, '{"version": 1}')
    assert (respuesta.input_tokens, respuesta.output_tokens) == (120, 80)


def test_la_clave_no_aparece_en_la_respuesta_ni_en_el_log(caplog):
    transporte = _Transporte((401, json.dumps({"error": {"message": "Incorrect API key: " + CLAVE}}).encode("utf-8")))

    with caplog.at_level(logging.DEBUG):
        respuesta = _pedir(transporte)

    assert respuesta.code == "credenciales_rechazadas"
    assert CLAVE not in repr(respuesta)
    assert CLAVE not in caplog.text


def test_una_clave_leida_de_un_fichero_vale_aunque_acabe_en_salto_de_linea():
    transporte = _Transporte()

    assert _pedir(transporte, clave=CLAVE + "\r\n").ok is True

    assert transporte.peticiones[0][1]["Authorization"] == "Bearer " + CLAVE


def test_si_la_cabecera_no_vale_la_clave_no_sale_en_el_error(caplog):
    """http.client pone la cabecera entera en su ValueError."""
    with caplog.at_level(logging.DEBUG):
        respuesta = _pedir(_Transporte(ValueError("Invalid header value b'Bearer %s'" % CLAVE)))

    assert (respuesta.ok, respuesta.detail) == (False, "ValueError")
    assert CLAVE not in caplog.text


# ---------------------------------------------------------------------------
# Sin lo necesario no se envia nada
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ajustes, gastado, clave, codigo", [
    ({"proveedor": {"modelo": ""}}, 0, CLAVE, "sin_modelo"),
    ({}, 0, CLAVE, "sin_modelo"),
    (AJUSTES, 0, "", "sin_credenciales"),
    (AJUSTES, 999, CLAVE, "presupuesto_agotado"),
])
def test_sin_modelo_sin_clave_o_sin_presupuesto_no_se_llama_al_proveedor(ajustes, gastado, clave, codigo):
    transporte = _Transporte()

    respuesta = _pedir(transporte, ajustes, gastado, clave)

    assert (respuesta.ok, respuesta.code) == (False, codigo)
    assert transporte.peticiones == []


def test_sin_clave_en_el_entorno_tampoco_se_llama(monkeypatch):
    monkeypatch.delenv(proveedor.KEY_VARIABLE, raising=False)
    transporte = _Transporte()

    assert _pedir(transporte, clave=None).code == "sin_credenciales"
    assert transporte.peticiones == []


# ---------------------------------------------------------------------------
# Cada fallo con su codigo, sin reintentos
# ---------------------------------------------------------------------------


def _error(mensaje: str, **extra: Any) -> bytes:
    return json.dumps({"error": dict({"message": mensaje}, **extra)}).encode("utf-8")


@pytest.mark.parametrize("respuesta, codigo", [
    ((401, _error("no autorizado")), "credenciales_rechazadas"),
    ((403, _error("prohibido")), "credenciales_rechazadas"),
    ((429, _error("sin saldo", code="insufficient_quota")), "sin_credito"),
    ((429, _error("demasiadas peticiones")), "limite_de_peticiones"),
    ((500, b"error interno"), "proveedor_no_disponible"),
    ((503, _error("sobrecargado")), "proveedor_no_disponible"),
    ((400, _error("modelo desconocido")), "peticion_rechazada"),
    (TimeoutError("tiempo agotado"), "sin_conexion"),
    (OSError("sin red"), "sin_conexion"),
    ((200, b"esto no es json"), "respuesta_ilegible"),
    ((200, _respuesta(status="incomplete")), "respuesta_incompleta"),
    ((200, _respuesta(output=[{"type": "function_call", "name": "borrar"}])), "herramienta_no_autorizada"),
    ((200, _respuesta(output=[{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}])), "rechazada"),
    ((200, _respuesta(output=[])), "respuesta_incompleta"),
])
def test_cada_fallo_tiene_su_codigo_y_no_se_reintenta(respuesta, codigo):
    transporte = _Transporte(respuesta)

    resultado = _pedir(transporte)

    assert (resultado.ok, resultado.code, resultado.text) == (False, codigo, "")
    assert len(transporte.peticiones) == 1


def test_una_respuesta_cortada_tambien_cuenta_sus_tokens():
    """Se cobra igual: sin contarla, repetir la orden no llegaria nunca al limite."""
    resultado = _pedir(_Transporte((200, _respuesta(status="incomplete"))))

    assert (resultado.ok, resultado.input_tokens, resultado.output_tokens) == (False, 120, 80)


# ---------------------------------------------------------------------------
# Modo de razonamiento
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tokens, estado", [(64, "confirmado"), (0, "no_confirmado")])
def test_el_razonamiento_solo_se_confirma_con_lo_que_mide_el_proveedor(tokens, estado):
    respuesta = _pedir(_Transporte((200, _respuesta(texto="x" * 5000, razonamiento=tokens))))

    assert respuesta.reasoning == estado


def test_si_el_modelo_no_admite_razonamiento_se_reenvia_una_vez_sin_el():
    transporte = _Transporte((400, _error("Unsupported parameter: 'reasoning.effort'")), (200, _respuesta()))

    respuesta = _pedir(transporte)

    assert (respuesta.ok, respuesta.reasoning) == (True, "no_soportado")
    assert "reasoning" in transporte.peticiones[0][2]
    assert "reasoning" not in transporte.peticiones[1][2]
    assert len(transporte.peticiones) == 2


def test_sin_razonamiento_configurado_no_se_pide():
    transporte = _Transporte()

    _pedir(transporte, {"proveedor": {"modelo": "m", "razonamiento": ""}})

    assert "reasoning" not in transporte.peticiones[0][2]
