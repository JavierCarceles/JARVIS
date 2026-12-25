# -*- coding: ascii -*-
"""
Teclado sobre el contrato de escritorio, en Windows y en macOS (14.2.9).

Las acciones de teclado envian sus teclas por el adaptador de escritorio: los
atajos de edicion con el modificador de cada sistema, el motivo si el sistema no
acepta la pulsacion, nada si la ventana pedida no tiene el foco y nada si la que
esta delante es la del propio JARVIS. El adaptador es un doble que anota lo que
recibe y pyautogui se sustituye: no se pulsa ni se escribe nada.
"""

from __future__ import annotations

import signal
from types import SimpleNamespace
from typing import Any, List, Optional

import pytest

from src.desktop import own_window
from src.desktop.platform_contract import PlatformErrorCode, PlatformResult
from src.hands.actions.action_registry import get_action_registry
from src.hands.input import keyboard

VENTANA = 7


class _Adaptador:
    """Adaptador de escritorio: anota teclas y texto, y dice que ventana tiene el foco."""

    def __init__(self, fallo: Optional[PlatformErrorCode] = None, en_frente: Optional[int] = VENTANA) -> None:
        self.fallo = fallo
        self.en_frente = en_frente
        self.teclas: List[List[str]] = []
        self.textos: List[str] = []
        self.cerradas: List[int] = []

    def _resultado(self) -> PlatformResult:
        if self.fallo is None:
            return PlatformResult.success(None)
        return PlatformResult.failure(self.fallo, "fallo simulado")

    def press_keys(self, keys: Any) -> PlatformResult:
        self.teclas.append(list(keys))
        return self._resultado()

    def type_text(self, text: str) -> PlatformResult:
        self.textos.append(text)
        return self._resultado()

    def is_foreground(self, window_id: int) -> bool:
        return self.en_frente == int(window_id)

    def get_foreground_window(self) -> PlatformResult:
        if self.en_frente is None:
            return PlatformResult.success(None)
        return PlatformResult.success(SimpleNamespace(window_id=self.en_frente))

    def close_window(self, window_id: int) -> PlatformResult:
        self.cerradas.append(int(window_id))
        return self._resultado()


class _Pyautogui:
    """Respaldo sustituido: anota lo que se le pide."""

    def __init__(self) -> None:
        self.combinaciones: List[List[str]] = []
        self.escritos: List[str] = []

    def hotkey(self, *keys: str) -> None:
        self.combinaciones.append(list(keys))

    def write(self, text: str, interval: float = 0.0) -> None:
        del interval
        self.escritos.append(text)


@pytest.fixture
def respaldo(monkeypatch) -> _Pyautogui:
    doble = _Pyautogui()
    monkeypatch.setattr(keyboard, "pyautogui", doble)
    monkeypatch.setattr(keyboard.time, "sleep", lambda segundos: None)
    return doble


@pytest.fixture
def montar(monkeypatch, respaldo):
    """Fija el adaptador y el sistema ("windows" o "macos") que ve el teclado."""
    del respaldo  # siempre sustituido: ningun test llega a pyautogui de verdad

    def fijar(adaptador: Any, sistema: str = "windows") -> Any:
        monkeypatch.setattr(keyboard, "_desktop_platform", lambda: adaptador)
        monkeypatch.setattr(keyboard, "is_macos", lambda: sistema == "macos")
        monkeypatch.setattr(keyboard, "is_windows", lambda: sistema == "windows")
        return adaptador

    return fijar


# ---------------------------------------------------------------------------
# La misma accion en los dos sistemas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sistema", ["windows", "macos"])
@pytest.mark.parametrize("accion, teclas", [
    (keyboard.copy_text, ["primary_modifier", "c"]),
    (keyboard.paste_text, ["primary_modifier", "v"]),
    (keyboard.cut_text, ["primary_modifier", "x"]),
    (keyboard.select_all_text, ["primary_modifier", "a"]),
    (keyboard.navigate_enter, ["enter"]),
    (keyboard.navigate_tab, ["tab"]),
])
def test_los_atajos_de_edicion_usan_el_modificador_del_sistema(montar, sistema, accion, teclas):
    adaptador = montar(_Adaptador(), sistema)

    assert accion() is True
    assert adaptador.teclas == [teclas]


@pytest.mark.parametrize("sistema, teclas", [("windows", ["alt", "tab"]), ("macos", ["primary_modifier", "tab"])])
def test_cambiar_de_ventana_es_el_atajo_de_cada_sistema(montar, sistema, teclas):
    adaptador = montar(_Adaptador(), sistema)

    assert keyboard.switch_window() is True
    assert adaptador.teclas == [teclas]


def test_el_menu_inicio_solo_existe_en_windows(montar):
    adaptador = montar(_Adaptador(), "macos")

    with pytest.raises(RuntimeError, match="solo existe en Windows"):
        keyboard.open_start_menu()
    assert adaptador.teclas == []

    en_windows = montar(_Adaptador(), "windows")
    assert keyboard.open_start_menu() is True
    assert en_windows.teclas == [["win"]]


def test_tabulador_hacia_atras_y_teclas_con_otro_nombre(montar):
    adaptador = montar(_Adaptador())

    assert keyboard.navigate_tab(forward=False) is True
    assert keyboard.press_key(" Esc ") is True
    assert keyboard.execute_hotkey("Control", "DEL") is True
    assert adaptador.teclas == [["shift", "tab"], ["escape"], ["ctrl", "delete"]]


# ---------------------------------------------------------------------------
# El resultado es el de la pulsacion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("accion", [
    keyboard.copy_text, keyboard.paste_text, keyboard.cut_text, keyboard.select_all_text,
    keyboard.navigate_enter, keyboard.switch_window, keyboard.close_window,
])
def test_si_el_sistema_rechaza_la_pulsacion_se_dice_por_que(montar, respaldo, accion):
    montar(_Adaptador(fallo=PlatformErrorCode.PERMISSION_DENIED))

    with pytest.raises(RuntimeError, match="fallo simulado"):
        accion()
    assert respaldo.combinaciones == []  # un fallo real no se tapa con el respaldo


def test_si_el_sistema_no_deja_escribir_se_dice_por_que(montar, respaldo):
    adaptador = montar(_Adaptador(fallo=PlatformErrorCode.SESSION_LOCKED))

    with pytest.raises(RuntimeError, match="No se pudo escribir el texto.*fallo simulado"):
        keyboard.type_text("hola")
    assert adaptador.textos == ["hola"]
    assert respaldo.escritos == []

    assert keyboard.type_text("") is False
    assert adaptador.textos == ["hola"]  # sin texto no se envia nada


@pytest.mark.parametrize("fallo", [PlatformErrorCode.NOT_SUPPORTED, PlatformErrorCode.DEPENDENCY_MISSING])
def test_el_respaldo_solo_entra_si_el_adaptador_no_admite_la_operacion(montar, respaldo, fallo):
    montar(_Adaptador(fallo=fallo), "macos")

    assert keyboard.copy_text() is True
    assert keyboard.type_text("hola") is True
    assert respaldo.combinaciones == [["command", "c"]]
    assert respaldo.escritos == ["hola"]


def test_sin_adaptador_se_usa_el_respaldo_con_el_modificador_de_windows(montar, respaldo):
    montar(None, "windows")

    assert keyboard.paste_text() is True
    assert respaldo.combinaciones == [["ctrl", "v"]]


# ---------------------------------------------------------------------------
# Foco
# ---------------------------------------------------------------------------


def test_con_otra_ventana_delante_no_se_envia_nada(montar, respaldo):
    adaptador = montar(_Adaptador(en_frente=99))

    assert keyboard.type_text("hola", window_id=VENTANA) is False
    assert keyboard.press_key("enter", window_id=VENTANA) is False
    assert keyboard.execute_hotkey("ctrl", "s", window_id=VENTANA) is False
    assert (adaptador.teclas, adaptador.textos) == ([], [])
    assert (respaldo.combinaciones, respaldo.escritos) == ([], [])


def test_con_la_ventana_pedida_delante_se_envia(montar):
    adaptador = montar(_Adaptador(en_frente=VENTANA))

    assert keyboard.type_text("hola", window_id=VENTANA) is True
    assert keyboard.press_key("enter", window_id=VENTANA) is True
    assert (adaptador.textos, adaptador.teclas) == (["hola"], [["enter"]])


def test_sin_adaptador_no_se_puede_saber_el_foco_y_no_se_envia(montar, respaldo):
    montar(None)

    assert keyboard.press_key("enter", window_id=VENTANA) is False
    assert respaldo.combinaciones == []


# ---------------------------------------------------------------------------
# Cerrar la ventana activa
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sistema", ["windows", "macos"])
def test_cerrar_pide_a_la_ventana_activa_que_se_cierre_sin_atajo(montar, sistema):
    adaptador = montar(_Adaptador(en_frente=VENTANA), sistema)

    assert keyboard.close_window() is True
    assert adaptador.cerradas == [VENTANA]
    assert adaptador.teclas == []


def test_sin_ventana_activa_no_se_cierra_nada(montar):
    adaptador = montar(_Adaptador(en_frente=None))

    with pytest.raises(RuntimeError, match="ninguna ventana"):
        keyboard.close_window()
    assert (adaptador.cerradas, adaptador.teclas) == ([], [])


def test_con_el_escritorio_delante_no_se_cierra_nada(montar):
    """Pedirle a la barra de tareas que se cierre saca el cuadro de apagar el equipo."""
    adaptador = montar(_ConVentana(app_identity="explorer.exe", extra={"class_name": "Shell_TrayWnd"}))

    with pytest.raises(RuntimeError, match="ninguna ventana"):
        keyboard.close_window()
    assert (adaptador.cerradas, adaptador.teclas) == ([], [])


# ---------------------------------------------------------------------------
# Por el registro de acciones
# ---------------------------------------------------------------------------


def test_la_combinacion_llega_por_el_registro_en_combo(montar):
    adaptador = montar(_Adaptador())
    registro = get_action_registry()

    assert registro.validate_action("execute_hotkey", {"combo": ["ctrl", "shift", "t"]}) is True
    assert registro.execute_action("execute_hotkey", {"combo": ["ctrl", "shift", "t"]}) is True
    assert adaptador.teclas == [["ctrl", "shift", "t"]]


def test_una_combinacion_vacia_no_pulsa_nada(montar):
    adaptador = montar(_Adaptador())

    assert keyboard.execute_hotkey() is False
    assert keyboard.execute_hotkey(combo=[]) is False
    assert adaptador.teclas == []


def test_cerrar_ventana_sigue_pidiendo_confirmacion():
    assert "destructive" in getattr(keyboard.close_window, "_jarvis_action_info").tags


def test_la_combinacion_tambien_vale_como_texto_y_es_el_primer_parametro_del_comando(montar):
    adaptador = montar(_Adaptador())
    registro = get_action_registry()

    assert keyboard.execute_hotkey(combo="ctrl + shift+t", hold_time=0) is True
    assert registro.validate_action("execute_hotkey", {"combo": "ctrl+c"}) is True
    assert adaptador.teclas == [["ctrl", "shift", "t"]]
    # Un comando [CMD: execute_hotkey(...)] asigna su primer argumento a ``combo``.
    assert list(getattr(keyboard.execute_hotkey, "_jarvis_action_info").parameters)[0] == "combo"


# ---------------------------------------------------------------------------
# Cerrar la ventana cuando el adaptador no sabe
# ---------------------------------------------------------------------------


class _SinLeerLaVentanaActiva(_Adaptador):
    """Adaptador que no sabe decir que ventana tiene el foco."""

    def get_foreground_window(self) -> PlatformResult:
        return PlatformResult.failure(PlatformErrorCode.NOT_SUPPORTED, "sin API de ventanas")


def test_en_macos_si_la_ventana_no_se_deja_cerrar_no_se_pulsa_ningun_atajo(montar, respaldo):
    adaptador = montar(_Adaptador(fallo=PlatformErrorCode.NOT_SUPPORTED), "macos")

    with pytest.raises(RuntimeError, match="no ofrece"):
        keyboard.close_window()
    assert adaptador.cerradas == [VENTANA]
    assert (adaptador.teclas, respaldo.combinaciones) == ([], [])


@pytest.mark.parametrize("adaptador", [
    _Adaptador(fallo=PlatformErrorCode.NOT_SUPPORTED),          # no sabe cerrar
    _SinLeerLaVentanaActiva(fallo=PlatformErrorCode.NOT_SUPPORTED),  # no sabe leer la ventana activa
])
def test_en_windows_alt_f4_es_el_respaldo_cuando_el_adaptador_no_sabe(montar, respaldo, adaptador):
    montar(adaptador, "windows")

    assert keyboard.close_window() is True
    assert respaldo.combinaciones == [["alt", "f4"]]


def test_un_fallo_que_no_es_falta_de_soporte_no_recurre_al_atajo(montar, respaldo):
    adaptador = montar(_Adaptador(fallo=PlatformErrorCode.PERMISSION_DENIED), "windows")

    with pytest.raises(RuntimeError, match="fallo simulado"):
        keyboard.close_window()
    assert (adaptador.teclas, respaldo.combinaciones) == ([], [])


# ---------------------------------------------------------------------------
# La ventana del propio JARVIS
# ---------------------------------------------------------------------------


class _ConVentana(_Adaptador):
    """Adaptador que describe la ventana que esta delante."""

    def __init__(self, **ventana: Any) -> None:
        super().__init__()
        self.ventana = SimpleNamespace(window_id=VENTANA, **ventana)

    def get_foreground_window(self) -> PlatformResult:
        return PlatformResult.success(self.ventana)


@pytest.fixture
def lanzado_por(monkeypatch):
    """Los procesos desde los que corre JARVIS y las ventanas de su consola."""
    def fijar(antepasados: Any, consola: Any = ()) -> None:
        monkeypatch.setattr(own_window, "_ancestors", lambda: dict(antepasados))
        monkeypatch.setattr(own_window, "_console_window_ids", lambda: set(consola))

    return fijar


@pytest.mark.parametrize("antepasados, consola", [
    ({40: "terminal"}, ()),            # macOS: la aplicacion Terminal
    ({40: "windowsterminal.exe"}, ()),
    ({}, (VENTANA,)),                  # Windows: la consola de este proceso
])
def test_en_la_ventana_de_jarvis_no_se_teclea_ni_se_cierra(montar, respaldo, lanzado_por, antepasados, consola):
    """Escribir ahi le hablaria a JARVIS; copiar o cerrar lo apagaria."""
    lanzado_por(antepasados, consola)
    adaptador = montar(_ConVentana(pid=40))

    for accion in (lambda: keyboard.type_text("hola"), keyboard.copy_text, keyboard.navigate_enter):
        with pytest.raises(RuntimeError, match="mi propia ventana"):
            accion()
    with pytest.raises(RuntimeError, match="me apago"):
        keyboard.close_window()

    assert (adaptador.teclas, adaptador.textos, adaptador.cerradas) == ([], [], [])
    assert (respaldo.combinaciones, respaldo.escritos) == ([], [])


def test_las_teclas_que_atiende_el_sistema_valen_con_jarvis_delante(montar, lanzado_por):
    """Cambiar de ventana es justo lo que hay que hacer cuando delante esta la suya."""
    lanzado_por({40: "terminal"})
    adaptador = montar(_ConVentana(pid=40))

    assert keyboard.switch_window() is True
    assert keyboard.press_key("volumeup") is True

    assert [teclas[-1] for teclas in adaptador.teclas] == ["tab", "volumeup"]


def test_en_el_editor_desde_el_que_corre_se_escribe_pero_no_se_cierra(montar, lanzado_por):
    lanzado_por({40: "code.exe"})
    adaptador = montar(_ConVentana(pid=40))

    assert keyboard.type_text("hola") is True
    with pytest.raises(RuntimeError, match="me apago"):
        keyboard.close_window()
    assert (adaptador.textos, adaptador.cerradas) == (["hola"], [])


def test_una_carpeta_no_es_la_ventana_de_jarvis_aunque_el_explorador_lo_lanzara(montar, lanzado_por):
    lanzado_por({40: "explorer.exe"})
    adaptador = montar(_ConVentana(pid=40, app_identity="explorer.exe", extra={"class_name": "CabinetWClass"}))

    assert keyboard.close_window() is True
    assert adaptador.cerradas == [VENTANA]


def test_copiar_no_se_toma_por_la_orden_de_apagarse(montar):
    """En la terminal de un editor, el Ctrl+C que manda JARVIS le llega a el."""
    class _Interrumpe(_Adaptador):
        def press_keys(self, keys: Any) -> PlatformResult:
            signal.raise_signal(signal.SIGINT)
            return super().press_keys(keys)

    antes = signal.getsignal(signal.SIGINT)
    montar(_Interrumpe())

    assert keyboard.copy_text() is True
    assert signal.getsignal(signal.SIGINT) is antes


# ---------------------------------------------------------------------------
# Combinaciones que se piden de viva voz
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sistema, pedido, teclas", [
    ("macos", "ctrl+c", ["primary_modifier", "c"]),
    ("macos", ["control", "shift", "t"], ["primary_modifier", "shift", "t"]),
    ("macos", "ctrl+tab", ["ctrl", "tab"]),             # cambiar de pestana es Control tambien en macOS
    ("macos", "ctrl+alt+shift+j", ["ctrl", "alt", "shift", "j"]),
    ("windows", "ctrl+c", ["ctrl", "c"]),
    ("windows", "ctrl++", ["ctrl", "+"]),               # ampliar: la ultima es la tecla +
    ("windows", "ctrl + +", ["ctrl", "+"]),
])
def test_cada_sistema_recibe_su_atajo(montar, sistema, pedido, teclas):
    adaptador = montar(_Adaptador(), sistema)

    assert keyboard.execute_hotkey(combo=pedido, hold_time=0) is True
    assert adaptador.teclas == [teclas]


@pytest.mark.parametrize("sistema, pedido", [("windows", "alt+f4"), ("macos", "cmd+q"), ("macos", "ctrl+q")])
def test_un_atajo_que_cierra_no_se_salta_la_pregunta(montar, sistema, pedido):
    adaptador = montar(_Adaptador(), sistema)

    with pytest.raises(RuntimeError, match="te pregunto antes"):
        keyboard.execute_hotkey(combo=pedido)
    assert adaptador.teclas == []
