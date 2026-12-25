# -*- coding: ascii -*-
"""
Captura de pantalla, de ventana y de region como acciones registradas (14.4).

Sobre un contrato de escritorio doble que entrega imagenes pequenas: cada
accion guarda un PNG de verdad en las Imagenes de un usuario de mentira, dice
donde y devuelve su ruta y su tamano, y si el sistema no deja capturar (o la region no tiene area) falla
sin dejar ningun fichero. No se captura la pantalla real ni se llama al
modelo de vision.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Optional

import numpy as np
import pytest

from src.desktop import screen_manager
from src.desktop.platform_contract import CaptureResult, DisplayInfo, PlatformErrorCode, PlatformResult, Rect
from src.desktop.screen_manager import MonitorInfo
from src.hands.actions import capture_actions
from src.hands.apps import applications_core


def _monitor(display_id: str, izquierda: float) -> DisplayInfo:
    caja = Rect(izquierda, 0.0, izquierda + 1920.0, 1080.0)
    return DisplayInfo(display_id=display_id, name=display_id, bounds=caja, work_area=caja,
                       pixel_width=1920, pixel_height=1080, is_primary=izquierda == 0.0)


class _Escritorio:
    """Contrato de escritorio que entrega una imagen de 4 x 3 y anota lo que se le pide."""

    platform_name = "prueba"

    def __init__(self, fallo: Optional[PlatformErrorCode] = None, sin_imagen: bool = False,
                 en_frente: Optional[str] = None) -> None:
        self.en_frente = en_frente
        self.fallo = fallo
        self.sin_imagen = sin_imagen
        self.pedidos: List[Any] = []

    def get_foreground_window(self) -> PlatformResult:
        ventana = SimpleNamespace(window_id=9, display_id=self.en_frente) if self.en_frente else None
        return PlatformResult.success(ventana)

    def enumerate_displays(self) -> PlatformResult:
        # Enumerados al reves: el orden que cuenta es el visual.
        return PlatformResult.success([_monitor("derecha", 1920.0), _monitor("izquierda", 0.0)])

    def _captura(self, pedido: Any) -> PlatformResult:
        self.pedidos.append(pedido)
        if self.fallo is not None:
            return PlatformResult.failure(self.fallo, "captura rechazada (falso)")
        imagen = None if self.sin_imagen else np.zeros((3, 4, 3), dtype=np.uint8)
        return PlatformResult.success(CaptureResult(
            region=Rect(0.0, 0.0, 4.0, 3.0), pixel_width=4, pixel_height=3, backend="doble",
            image=imagen, channels="RGB"))

    def capture_display(self, display_id: str) -> PlatformResult:
        return self._captura(("display", display_id))

    def capture_window(self, window_id: int) -> PlatformResult:
        return self._captura(("window", int(window_id)))

    def capture_region(self, region: Rect) -> PlatformResult:
        return self._captura(("region", region.left, region.top, region.right, region.bottom))


@pytest.fixture
def carpeta(tmp_path, monkeypatch):
    """La carpeta del usuario, con sus Imagenes, y los temporales son del test y se borran solos."""
    (tmp_path / "Pictures").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
    return tmp_path


class _Pantallas:
    """Las pantallas numeradas como al mover una ventana: en este equipo, la 1 es la de la derecha."""

    def __init__(self) -> None:
        self.monitores = [
            MonitorInfo(handle=0, left=izquierda, top=0, right=izquierda + 1920, bottom=1080, width=1920, height=1080,
                        monitor_id=numero)
            for numero, izquierda in ((1, 1920), (2, 0))]

    def refresh_monitors(self) -> bool:
        return True

    def get_monitor(self, numero: int) -> Any:
        return next((m for m in self.monitores if m.monitor_id == numero), None)


@pytest.fixture
def montar(monkeypatch, carpeta):
    del carpeta  # solo se pide por su efecto

    def fijar(escritorio: Any, ventana: Any = SimpleNamespace(window_id=7)) -> Any:
        monkeypatch.setattr(capture_actions, "_desktop", lambda: escritorio)
        monkeypatch.setattr(screen_manager, "get_screen_manager", _Pantallas)
        servicio = SimpleNamespace(
            window_of=lambda nombre: ventana, adapter=SimpleNamespace(_get_desktop=lambda: escritorio))
        monkeypatch.setattr(applications_core, "_launch_service_for_open", lambda: servicio)
        return escritorio

    return fijar


def _es_un_png(resultado: Any) -> bool:
    with open(resultado["path"], "rb") as fichero:
        return fichero.read(8) == b"\x89PNG\r\n\x1a\n"


def test_la_pantalla_dos_es_la_misma_que_al_mover_una_ventana_y_se_dice_donde_queda(montar, carpeta):
    escritorio = montar(_Escritorio())

    resultado = capture_actions.capture_screen(2)

    assert escritorio.pedidos == [("display", "izquierda")]
    assert (resultado["success"], resultado["width"], resultado["height"]) == (True, 4, 3)
    assert _es_un_png(resultado)
    assert Path(resultado["path"]).parent == carpeta / "Pictures" / "JARVIS"
    assert "Im\u00e1genes" in resultado["message"]
    assert not list(carpeta.glob("jarvis_calib_*"))  # la temporal no se queda


@pytest.mark.parametrize("en_frente, capturada", [("derecha", "derecha"), (None, "izquierda")])
def test_sin_numero_se_captura_la_pantalla_en_la_que_se_esta(montar, en_frente, capturada):
    """La de la ventana activa; si no hay ninguna, la principal."""
    escritorio = montar(_Escritorio(en_frente=en_frente))

    assert "la pantalla guardada" in capture_actions.capture_screen()["message"]
    assert escritorio.pedidos == [("display", capturada)]


def test_sin_carpeta_de_imagenes_se_queda_en_la_temporal_y_se_dice(montar, carpeta):
    montar(_Escritorio())
    (carpeta / "Pictures").rmdir()

    resultado = capture_actions.capture_screen()

    assert _es_un_png(resultado)
    assert Path(resultado["path"]).parent == carpeta
    assert "carpeta temporal" in resultado["message"]


@pytest.mark.parametrize("numero", [0, 3, -1])
def test_un_monitor_que_no_existe_no_captura_nada(montar, numero):
    escritorio = montar(_Escritorio())

    with pytest.raises(ValueError, match="No existe la pantalla"):
        capture_actions.capture_screen(numero)
    assert escritorio.pedidos == []


def test_capturar_la_ventana_de_una_aplicacion(montar):
    escritorio = montar(_Escritorio())

    resultado = capture_actions.capture_application_window("Editor")

    assert escritorio.pedidos == [("window", 7)]
    assert _es_un_png(resultado)


def test_sin_ventana_identificada_no_se_captura_nada(montar):
    escritorio = montar(_Escritorio(), ventana=None)

    with pytest.raises(RuntimeError, match="ninguna ventana de Editor"):
        capture_actions.capture_application_window("Editor")
    assert escritorio.pedidos == []


def test_capturar_una_region(montar):
    escritorio = montar(_Escritorio())

    resultado = capture_actions.capture_region(10, 20, 300, 200)

    assert escritorio.pedidos == [("region", 10.0, 20.0, 310.0, 220.0)]
    assert _es_un_png(resultado)


@pytest.mark.parametrize("region", [(0, 0, 0, 10), (0, 0, 10, -5), ("a", 0, 10, 10), (0, 0, True, 10)])
def test_una_region_sin_area_o_mal_escrita_se_rechaza(montar, region):
    escritorio = montar(_Escritorio())

    with pytest.raises(ValueError):
        capture_actions.capture_region(*region)
    assert escritorio.pedidos == []


@pytest.mark.parametrize("escritorio", [
    _Escritorio(fallo=PlatformErrorCode.PERMISSION_DENIED),  # sin permiso de grabacion de pantalla
    _Escritorio(fallo=PlatformErrorCode.PROTECTED),          # ventana protegida
    _Escritorio(sin_imagen=True),                            # captura vacia
])
def test_si_el_sistema_no_deja_capturar_la_accion_falla_y_no_queda_fichero(montar, carpeta, escritorio):
    montar(escritorio)

    with pytest.raises(RuntimeError, match="No se pudo capturar"):
        capture_actions.capture_application_window("Editor")
    assert [ruta for ruta in carpeta.rglob("*") if ruta.is_file()] == []


def test_las_capturas_son_acciones_registradas_que_el_planificador_no_ve():
    for accion in (capture_actions.capture_screen, capture_actions.capture_application_window,
                   capture_actions.capture_region, capture_actions.detect_screen_elements):
        info = getattr(accion, "_jarvis_action_info")
        assert info.planner_enabled is False
    assert getattr(capture_actions.capture_region, "_jarvis_action_info").capability == "screenshot"
