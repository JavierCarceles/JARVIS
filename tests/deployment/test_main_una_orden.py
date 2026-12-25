# -*- coding: utf-8 -*-
"""
Que hace ``main.py`` con una frase: por que via se atiende, que se dice y que se
guarda. El cerebro, el ejecutor, la memoria y la boca son dobles que anotan lo
que se les pide; la decision es la de ``main.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from src.brain.clarification import ClarificationRequest, get_clarification_channel

try:
    import main
except SystemExit as exc:  # falta un paquete obligatorio: main lo explica y sale
    # Lo que no se puede importar de JARVIS mismo es un fallo, no un equipo a medio instalar.
    if str(getattr(exc.__context__, "name", None) or "src").partition(".")[0] != "src":
        pytest.skip(str(exc), allow_module_level=True)
    raise


class _Ejecutor:
    """Ejecuta lo que se le pide y anota el resultado como el de verdad (``last_outcome``)."""

    def __init__(self, acciones: Any = (), resultado: str = "Hecho", exito: bool = True) -> None:
        self.acciones = set(acciones)
        self.resultado = resultado
        self.exito = exito
        self.sugerencias: List[Dict[str, Any]] = []
        self.pedidos: List[str] = []
        self.last_outcome: Optional[Dict[str, Any]] = None

    def get_command_info(self, nombre: str) -> Any:
        return {"name": nombre} if nombre in self.acciones else None

    def get_command_suggestions(self, frase: str) -> List[Dict[str, Any]]:
        return self.sugerencias

    def process_and_execute(self, comando: str) -> str:
        self.pedidos.append(comando)
        self.last_outcome = {"success": self.exito}
        return self.resultado


class _Memoria:
    def __init__(self, alias: Optional[Dict[str, str]] = None) -> None:
        self.alias = alias or {}
        self.guardados: List[Any] = []
        self.conversacion: List[Any] = []

    def get_alias(self, frase: str) -> Optional[str]:
        return self.alias.get(frase)

    def save_alias(self, frase: str, comando: str) -> bool:
        self.guardados.append((frase, comando))
        return True

    def save_conversation(self, dicho: str, respuesta: str, *_resto: Any) -> None:
        self.conversacion.append((dicho, respuesta))


@pytest.fixture(autouse=True)
def _sin_preguntas_ni_automejora(monkeypatch):
    get_clarification_channel().cancel_pending()
    monkeypatch.setattr(main, "handle_voice_order", lambda frase, preguntar: None)
    monkeypatch.setattr(main, "save_learned", lambda: None)
    yield
    get_clarification_channel().cancel_pending()


def _sesion(ejecutor: _Ejecutor, memoria: Optional[_Memoria] = None, respuesta: str = "",
            escuchar: Any = lambda: None, mouth: Any = None) -> main._Sesion:
    cerebro = SimpleNamespace(frases=[], think=None)

    def think(frase: str, use_legacy_execution: bool = False) -> str:
        cerebro.frases.append(frase)
        return respuesta

    cerebro.think = think
    return main._Sesion(
        brain=cerebro, executor=ejecutor, memory=memoria or _Memoria(), escuchar=escuchar, mouth=mouth)


def test_un_alias_registrado_se_ejecuta_una_vez_y_sin_preguntar_al_cerebro():
    ejecutor = _Ejecutor({"abrir_chrome"})
    sesion = _sesion(ejecutor, _Memoria({"abre el navegador": "abrir_chrome"}))

    assert main._responder(sesion, "abre el navegador") == "Hecho"
    assert ejecutor.pedidos == ["[CMD: abrir_chrome]"]
    assert sesion.brain.frases == []


def test_un_alias_que_acaba_bien_sin_decir_nada_no_se_ejecuta_dos_veces():
    ejecutor = _Ejecutor({"abrir_chrome"}, resultado="")
    sesion = _sesion(ejecutor, _Memoria({"abre el navegador": "abrir_chrome"}))

    assert main._responder(sesion, "abre el navegador") == ""
    assert len(ejecutor.pedidos) == 1
    assert sesion.brain.frases == []


def test_un_alias_a_una_accion_que_no_existe_sigue_al_cerebro():
    ejecutor = _Ejecutor()
    sesion = _sesion(ejecutor, _Memoria({"abre whatsapp": "abrir_whatsapp"}), respuesta="No puedo.")

    assert main._responder(sesion, "abre whatsapp") == "No puedo."
    assert ejecutor.pedidos == []


@pytest.mark.parametrize("contestacion, se_ejecuta", [("s\u00ed", True), ("no", False), ("sigue", False), (None, False)])
def test_una_sugerencia_solo_se_ejecuta_si_se_acepta(contestacion, se_ejecuta):
    ejecutor = _Ejecutor()
    ejecutor.sugerencias = [{"command": "minimize_window", "score": 0.95}]
    memoria = _Memoria()
    sesion = _sesion(ejecutor, memoria, respuesta="Dime otra cosa.", escuchar=lambda: contestacion)

    dicho = main._responder(sesion, "minimize")

    assert (ejecutor.pedidos == ["[CMD: minimize_window]"]) is se_ejecuta
    assert (dicho == "Hecho") is se_ejecuta
    assert (memoria.guardados == [("minimize", "minimize_window")]) is se_ejecuta


def test_una_sugerencia_poco_parecida_o_desactivada_no_se_pregunta(monkeypatch):
    ejecutor = _Ejecutor()
    ejecutor.sugerencias = [{"command": "minimize_window", "score": 0.3}]
    preguntas: List[str] = []
    sesion = _sesion(ejecutor, respuesta="Vale.", escuchar=lambda: preguntas.append("se pregunto"))
    main._responder(sesion, "minimiza")
    assert preguntas == []

    ejecutor.sugerencias = [{"command": "minimize_window", "score": 1.0}]
    monkeypatch.setattr(main, "get_predictive_config", lambda: SimpleNamespace(enabled=False, prediction_threshold=0.1))
    main._responder(sesion, "minimiza")
    assert preguntas == []


def test_un_comando_del_cerebro_se_ejecuta_y_se_aprende_si_no_lleva_argumentos():
    ejecutor = _Ejecutor()
    memoria = _Memoria()

    main._responder(_sesion(ejecutor, memoria, respuesta="[CMD: maximize_window]"), "agranda la ventana")
    main._responder(_sesion(ejecutor, memoria, respuesta="[CMD: open_application('Spotify')]"), "pon spotify")

    assert ejecutor.pedidos == ["[CMD: maximize_window]", "[CMD: open_application('Spotify')]"]
    assert memoria.guardados == [("agranda la ventana", "maximize_window")]


def test_un_comando_que_falla_no_se_aprende():
    memoria = _Memoria()
    ejecutor = _Ejecutor(resultado="No hay ninguna ventana.", exito=False)

    assert main._responder(_sesion(ejecutor, memoria, respuesta="[CMD: maximize_window]"), "agranda") == (
        "No hay ninguna ventana.")
    assert memoria.guardados == []


def test_con_una_pregunta_pendiente_la_frase_va_directa_al_cerebro():
    get_clarification_channel().ask(
        ClarificationRequest(kind="confirmation", reason="prueba", question="\u00bfCierro Spotify?"))
    ejecutor = _Ejecutor({"abrir_chrome"})
    sesion = _sesion(ejecutor, _Memoria({"si": "abrir_chrome"}), respuesta="Cerrado.")

    assert main._responder(sesion, "si") == "Cerrado."
    assert ejecutor.pedidos == []


@pytest.mark.parametrize("dicho", ["abre el navegador", "no, mejor abre el navegador"])
def test_una_orden_en_vez_de_la_respuesta_sigue_el_camino_de_siempre(dicho):
    """Tambien su alias: sin el, dependeria de que el modelo la entendiera."""
    canal = get_clarification_channel()
    canal.ask(ClarificationRequest(kind="confirmation", reason="prueba", question="\u00bfCierro Spotify?"))
    ejecutor = _Ejecutor({"abrir_chrome"})
    sesion = _sesion(ejecutor, _Memoria({"abre el navegador": "abrir_chrome"}))

    assert main._responder(sesion, dicho) == "Hecho"
    assert ejecutor.pedidos == ["[CMD: abrir_chrome]"]
    assert sesion.brain.frases == []
    assert not canal.has_pending


def test_la_orden_de_automejora_se_atiende_antes_que_el_cerebro(monkeypatch):
    monkeypatch.setattr(main, "handle_voice_order", lambda frase, preguntar: "Mejora anotada.")
    # Tampoco es una orden de cambiar la voz, aunque la explicacion la nombre.
    boca = SimpleNamespace(get_available_voices=lambda: pytest.fail("no se pide otra voz"))
    sesion = _sesion(_Ejecutor(), mouth=boca)
    assert main._responder(sesion, "jarvis mejorate para cambiar la voz con un menu") == "Mejora anotada."
    assert sesion.brain.frases == []


def test_un_fallo_del_cerebro_se_dice_y_no_tumba_el_bucle():
    def estropeado(frase: str, use_legacy_execution: bool = False) -> str:
        raise TimeoutError("La llamada no ha terminado en 120 s")

    sesion = _sesion(_Ejecutor())
    sesion.brain.think = estropeado
    assert "120 s" in main._responder(sesion, "hola")


# ---------------------------------------------------------------------------
# Voz, teclado y bucle
# ---------------------------------------------------------------------------

VOCES = ["af_heart", "am_eric", "ef_dora", "em_alex", "am_alex", "hf_alpha"]


@pytest.mark.parametrize("frase, voz", [
    ("cambia la voz a dora", "ef_dora"),
    ("cambia la voz a em_alex", "em_alex"),
    ("pon la voz de alex", "em_alex"),
    ("usa la voz eric", "am_eric"),
    ("usa la voz de nadie", None),
])
def test_la_voz_se_elige_por_nombre_y_se_prefiere_la_espanola(frase, voz):
    assert main._resolve_voice_id(frase, VOCES) == voz


def test_el_cambio_de_voz_se_dice_y_no_llega_al_cerebro():
    boca = SimpleNamespace(
        dichas=[], get_available_voices=lambda: VOCES, set_voice=lambda voz: True, speak=lambda texto: None)
    sesion = _sesion(_Ejecutor(), mouth=boca)
    assert main._responder(sesion, "cambia la voz a dora") == "Voz cambiada a ef_dora."
    assert sesion.brain.frases == []


@pytest.mark.parametrize("linea, orden", [("  abre chrome ", "abre chrome"), ("", None)])
def test_las_ordenes_se_pueden_escribir(monkeypatch, linea, orden):
    monkeypatch.setattr("builtins.input", lambda aviso: linea)
    assert main._leer_orden_de_teclado() == orden


def test_el_fin_de_la_entrada_apaga_como_ctrl_c(monkeypatch):
    def se_acabo(aviso: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", se_acabo)
    with pytest.raises(KeyboardInterrupt):
        main._leer_orden_de_teclado()


def test_las_banderas_de_arranque():
    assert vars(main._parse_args([])) == {"texto": False, "sin_inventario": False}
    assert vars(main._parse_args(["--texto", "--sin-inventario"])) == {"texto": True, "sin_inventario": True}


def test_el_bucle_dice_la_respuesta_y_la_guarda_hasta_que_se_apaga():
    frases = iter(["hola"])

    def escuchar() -> str:
        try:
            return next(frases)
        except StopIteration:
            raise KeyboardInterrupt from None

    memoria = _Memoria()
    dichas: List[str] = []
    boca = SimpleNamespace(speak=dichas.append, get_available_voices=lambda: VOCES)
    with pytest.raises(KeyboardInterrupt):
        main._bucle(_sesion(_Ejecutor(), memoria, respuesta="Hola, Javier.", escuchar=escuchar, mouth=boca))

    assert dichas == ["Hola, Javier."]
    assert memoria.conversacion == [("hola", "Hola, Javier.")]


def test_una_orden_que_falla_se_dice_y_se_sigue_escuchando(monkeypatch):
    def disco_lleno(frase: str, preguntar: Any) -> None:
        raise OSError("disco lleno")

    monkeypatch.setattr(main, "handle_voice_order", disco_lleno)
    frases = iter(["jarvis mejorate", "hola"])

    def escuchar() -> str:
        try:
            return next(frases)
        except StopIteration:
            raise KeyboardInterrupt from None

    memoria = _Memoria()
    with pytest.raises(KeyboardInterrupt):
        main._bucle(_sesion(_Ejecutor(), memoria, escuchar=escuchar))

    assert [(dicho, "disco lleno" in respuesta) for dicho, respuesta in memoria.conversacion] == [
        ("jarvis mejorate", True), ("hola", True)]


def test_una_pregunta_larga_no_caduca_mientras_se_dice(monkeypatch):
    canal = get_clarification_channel()
    ahora = [1000.0]
    monkeypatch.setattr(canal, "_clock", lambda: ahora[0])
    pendientes: List[bool] = []

    def think(frase: str, use_legacy_execution: bool = False) -> str:
        pendientes.append(canal.has_pending)
        if frase == "cierra todo":
            canal.ask(ClarificationRequest(kind="confirmation", reason="prueba", question="\u00bfSeguro?"))
        return "\u00bfSeguro?"

    def speak(texto: str) -> None:
        ahora[0] += 90.0  # decirla tarda mas que el plazo para contestarla

    frases = iter(["cierra todo", "s\u00ed"])

    def escuchar() -> str:
        try:
            return next(frases)
        except StopIteration:
            raise KeyboardInterrupt from None

    sesion = _sesion(_Ejecutor(), escuchar=escuchar, mouth=SimpleNamespace(speak=speak, get_available_voices=lambda: VOCES))
    sesion.brain.think = think
    with pytest.raises(KeyboardInterrupt):
        main._bucle(sesion)

    assert pendientes == [False, True]


# ---------------------------------------------------------------------------
# Arranque y apagado
# ---------------------------------------------------------------------------


def test_al_apagar_se_guarda_lo_medido_desde_la_ultima_orden(monkeypatch):
    guardados: List[str] = []

    def se_apaga(sesion: Any) -> None:
        raise KeyboardInterrupt(sesion)

    monkeypatch.setattr(main.os, "chdir", lambda carpeta: None)
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    monkeypatch.setattr(main, "_arrancar", lambda args: "sesion")
    monkeypatch.setattr(main, "_bucle", se_apaga)
    monkeypatch.setattr(main, "save_learned", lambda: guardados.append("guardado"))

    main.main(["--texto"])

    assert guardados == ["guardado"]


def test_el_progreso_del_inventario_no_llena_la_consola_ni_el_log(monkeypatch):
    """El recorrido avisa en cada carpeta del disco."""
    avisos: List[Any] = []
    ahora = [0.0]
    monkeypatch.setattr(main.inventario_logger, "info", lambda *args: avisos.append(args))
    avisar = main._avisador_de_progreso(clock=lambda: ahora[0])
    progreso = SimpleNamespace(cobertura_global=1.0, entradas_procesadas=9, volumenes_completados=0, total_volumenes=1)

    for segundo in range(61):
        ahora[0] = float(segundo)
        avisar(progreso)

    assert len(avisos) == 3  # al empezar, a los 30 segundos y al minuto
    assert main.inventario_logger.name != main.logger.name  # la consola solo muestra la conversacion


def test_sin_inventario_la_base_se_crea_antes_de_leer_sus_candidatos(monkeypatch):
    from src.hands.apps import application_discovery, applications_core
    from src.hands.calibration import calibration_manager
    from src.hands.inventory import system_inventory

    orden: List[str] = []
    almacen = SimpleNamespace(initialize=lambda: orden.append("crear"))

    class _Descubridor:
        def __init__(self, storage: Any, **_resto: Any) -> None:
            assert storage is almacen

        def programar_registro_candidatos_inventario(self, esperar_a: Any) -> None:
            assert esperar_a is None
            orden.append("leer")

    monkeypatch.setattr(main, "_almacen_de_inventario", lambda: almacen)
    monkeypatch.setattr(application_discovery, "ApplicationDiscovery", _Descubridor)
    monkeypatch.setattr(applications_core, "get_application_manager", lambda: None)
    monkeypatch.setattr(calibration_manager, "get_calibration_manager", lambda: None)
    monkeypatch.setattr(system_inventory, "generate_machine_id", lambda: "equipo")

    main._programar_registro_de_candidatos(None)

    assert orden == ["crear", "leer"]


def test_una_boca_que_falla_no_tumba_el_bucle():
    def rota(texto: str) -> None:
        raise OSError("sin altavoz")

    _sesion(_Ejecutor(), mouth=SimpleNamespace(speak=rota)).hablar("hola")
