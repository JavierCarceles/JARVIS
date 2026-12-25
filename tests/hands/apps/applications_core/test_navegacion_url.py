# -*- coding: ascii -*-
"""
Navegador: abrir una direccion validada y manejar pestanas (14.3).

``navigate_to_url`` solo abre direcciones http o https y es ya una accion
registrada. Las acciones de pestanas envian el atajo solo a la ventana del
navegador y solo si esta delante, y ``browser_close_tab`` no cierra nada que
JARVIS no haya abierto. El abridor de direcciones, el servicio de lanzamiento
y el escritorio son dobles: no se abre ningun navegador ni se pulsa nada.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List, Optional

import pytest

from src.desktop.platform_contract import PlatformErrorCode, PlatformResult
from src.hands.apps import applications_core
from src.hands.apps.applications_core import navigate_to_url
from src.hands.browsers import tabs

VENTANA = 7


# ---------------------------------------------------------------------------
# Abrir una direccion
# ---------------------------------------------------------------------------


@pytest.fixture
def abiertas(monkeypatch) -> List[str]:
    """Direcciones que se le piden al navegador predeterminado (doble)."""
    pedidas: List[str] = []
    monkeypatch.setattr(applications_core.webbrowser, "open", lambda url: pedidas.append(url) or True)
    return pedidas


@pytest.mark.parametrize("url", [
    "https://example.com", "http://example.com/ruta?x=1", "  https://example.com/a%20b  ",
])
def test_una_direccion_http_o_https_se_abre_una_sola_vez(abiertas, url):
    dicho = navigate_to_url(url)

    assert abiertas == [url.strip()]
    assert url.strip() in dicho


@pytest.mark.parametrize("url", [
    "ftp://example.com", "file:///etc/passwd", "javascript:alert(1)", "example.com",
    "https://", "https://exa mple.com", "chrome://settings",
])
def test_una_direccion_que_no_es_web_se_rechaza_sin_abrir_nada(abiertas, url):
    with pytest.raises(ValueError, match="URL no admitida"):
        navigate_to_url(url)
    assert abiertas == []


def test_la_navegacion_es_una_accion_registrada_que_no_se_confunde_con_navegar_en_una_aplicacion():
    info = getattr(navigate_to_url, "_jarvis_action_info")

    assert (info.name, info.capability) == ("navigate_to_url", "open_url")
    assert info.effects == ["url_changed"]
    assert list(info.parameters) == ["url"]


# ---------------------------------------------------------------------------
# Pestanas
# ---------------------------------------------------------------------------


class _Escritorio:
    """Contrato de escritorio: que ventana esta delante y que teclas se han enviado."""

    def __init__(self, en_frente: Optional[int] = VENTANA, se_deja_activar: bool = True, programa: str = "") -> None:
        self.en_frente = en_frente
        self.programa = programa
        self.se_deja_activar = se_deja_activar
        self.teclas: List[List[str]] = []
        self.activadas: List[int] = []
        self.rechaza_teclas = False

    def is_foreground(self, window_id: int) -> bool:
        return self.en_frente == int(window_id)

    def get_foreground_window(self) -> PlatformResult:
        return PlatformResult.success(SimpleNamespace(window_id=self.en_frente, app_identity=self.programa))

    def activate_window(self, window_id: int) -> PlatformResult:
        self.activadas.append(int(window_id))
        if not self.se_deja_activar:
            return PlatformResult.failure(PlatformErrorCode.VERIFICATION_FAILED, "no quedo delante")
        self.en_frente = int(window_id)
        return PlatformResult.success(None)

    def press_keys(self, keys: Any) -> PlatformResult:
        self.teclas.append(list(keys))
        if self.rechaza_teclas:
            return PlatformResult.failure(PlatformErrorCode.PERMISSION_DENIED, "sin permiso")
        return PlatformResult.success(None)


@pytest.fixture
def navegador(monkeypatch):
    """Monta un navegador con una ventana (o sin ninguna) sobre el escritorio dado."""
    monkeypatch.setattr(tabs, "_opened_tabs", {})

    def montar(escritorio: Any, con_ventana: bool = True, otras: Any = ()) -> Any:
        ventana = SimpleNamespace(window_id=VENTANA) if con_ventana else None
        todas = [v for v in (ventana, *(SimpleNamespace(window_id=otra) for otra in otras)) if v is not None]
        servicio = SimpleNamespace(
            window_of=lambda nombre: ventana,
            windows_of=lambda nombre: todas,
            adapter=SimpleNamespace(_get_desktop=lambda: escritorio),
        )
        monkeypatch.setattr(applications_core, "_launch_service_for_open", lambda: servicio)
        return escritorio

    return montar


def test_pestana_nueva_envia_el_atajo_a_la_ventana_del_navegador(navegador):
    escritorio = navegador(_Escritorio())

    assert "Chrome" in tabs.browser_new_tab("Chrome")
    assert escritorio.teclas == [["primary_modifier", "t"]]
    assert escritorio.activadas == []  # ya estaba delante


def test_si_el_navegador_no_esta_delante_se_trae_al_frente_antes(navegador):
    escritorio = navegador(_Escritorio(en_frente=99))

    tabs.browser_new_tab("Google Chrome")

    assert escritorio.activadas == [VENTANA]
    assert escritorio.teclas == [["primary_modifier", "t"]]


def test_si_no_se_puede_traer_al_frente_no_se_envia_ningun_atajo(navegador):
    escritorio = navegador(_Escritorio(en_frente=99, se_deja_activar=False))

    with pytest.raises(RuntimeError, match="al frente"):
        tabs.browser_new_tab("Chrome")
    assert escritorio.teclas == []


@pytest.mark.parametrize("accion", [tabs.browser_new_tab, tabs.browser_close_tab, tabs.browser_switch_tab])
def test_lo_que_no_es_un_navegador_o_no_tiene_ventana_no_recibe_teclas(navegador, accion):
    escritorio = navegador(_Escritorio())
    for nombre in ("Bloc de notas", "Knowledge Base"):  # "Knowledge" contiene "edge"
        with pytest.raises(ValueError, match="no es un navegador"):
            accion(nombre)

    sin_ventana = navegador(_Escritorio(), con_ventana=False)
    with pytest.raises(RuntimeError, match="ninguna ventana"):
        accion("Firefox")

    assert (escritorio.teclas, sin_ventana.teclas) == ([], [])


@pytest.mark.parametrize("programa", ["chrome.exe", "msedge.exe", "com.apple.Safari", "com.microsoft.edgemac"])
def test_sin_decir_cual_vale_el_navegador_que_esta_delante(navegador, programa):
    escritorio = navegador(_Escritorio(en_frente=30, programa=programa))

    assert tabs.browser_new_tab() == "Pesta\u00f1a nueva abierta en el navegador"
    assert (escritorio.teclas, escritorio.activadas) == ([["primary_modifier", "t"]], [])


@pytest.mark.parametrize("programa", ["notepad.exe", "com.knowledgebase.app", ""])
def test_sin_decir_cual_y_sin_navegador_delante_se_pregunta(navegador, programa):
    escritorio = navegador(_Escritorio(programa=programa))

    with pytest.raises(ValueError, match="Dime en qu"):
        tabs.browser_new_tab()
    assert escritorio.teclas == []


def test_con_dos_ventanas_el_atajo_va_a_la_que_esta_delante(navegador):
    """JARVIS abrio una y el usuario esta en otra del mismo navegador."""
    escritorio = navegador(_Escritorio(en_frente=30), otras=[30])

    tabs.browser_new_tab("Chrome")

    assert (escritorio.teclas, escritorio.activadas) == ([["primary_modifier", "t"]], [])


def test_cerrar_pestana_solo_cierra_las_que_abrio_jarvis(navegador):
    escritorio = navegador(_Escritorio())

    with pytest.raises(RuntimeError, match="no ha abierto ninguna"):
        tabs.browser_close_tab("Chrome")
    assert escritorio.teclas == []

    tabs.browser_new_tab("Chrome")
    tabs.browser_close_tab("Chrome")
    assert escritorio.teclas == [["primary_modifier", "t"], ["primary_modifier", "w"]]

    with pytest.raises(RuntimeError, match="no ha abierto ninguna"):
        tabs.browser_close_tab("Chrome")
    assert len(escritorio.teclas) == 2


def test_si_el_sistema_rechaza_el_atajo_la_pestana_no_cuenta_como_abierta(navegador):
    escritorio = navegador(_Escritorio())
    escritorio.rechaza_teclas = True

    with pytest.raises(RuntimeError, match="No se pudo abrir"):
        tabs.browser_new_tab("Chrome")

    escritorio.rechaza_teclas = False
    with pytest.raises(RuntimeError, match="no ha abierto ninguna"):
        tabs.browser_close_tab("Chrome")


@pytest.mark.parametrize("adelante, teclas", [(True, ["ctrl", "tab"]), (False, ["ctrl", "shift", "tab"])])
def test_cambiar_de_pestana(navegador, adelante, teclas):
    escritorio = navegador(_Escritorio())

    tabs.browser_switch_tab("Edge", forward=adelante)

    assert escritorio.teclas == [teclas]
