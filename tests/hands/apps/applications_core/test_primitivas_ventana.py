# -*- coding: ascii -*-
"""
Primitivas de ventana de una aplicacion: activar, cerrar, esperar, mover y maximizar (14.1, 14.4.1).

Las acciones registradas sobre un servicio de lanzamiento y un escritorio
dobles: activar trae al frente la ventana identificada y no toca nada si no
la hay; cerrar pide el cierre a sus ventanas y solo a las suyas, sin terminar
procesos; esperar mira el sistema; mover y maximizar van por el contrato de
escritorio fuera de Windows. No se abre, mueve ni cierra ninguna ventana real.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from src.desktop.platform_contract import DisplayInfo, PlatformErrorCode, PlatformResult, Rect, WindowInfo
from src.hands.apps import applications_core
from src.hands.apps.applications_core import (
    activate_application,
    close_application,
    maximize_or_restore_application,
    move_application_to_monitor,
    open_application,
    wait_for_application_state,
)

APP = "Editor"


def _ventana(window_id: int, **campos: Any) -> WindowInfo:
    return WindowInfo(window_id=window_id, pid=100, is_visible=True, **campos)


def _monitor(display_id: str, izquierda: float, principal: bool = False) -> DisplayInfo:
    caja = Rect(izquierda, 0.0, izquierda + 1920.0, 1080.0)
    return DisplayInfo(display_id=display_id, name=display_id, bounds=caja, work_area=caja,
                       pixel_width=1920, pixel_height=1080, is_primary=principal)


class _Escritorio:
    """Contrato de escritorio: ventanas por identificador y lo que se les ha pedido."""

    platform_name = "prueba"

    def __init__(self, ventanas: List[WindowInfo], monitores: Any = ()) -> None:
        self.ventanas: Dict[int, WindowInfo] = {int(v.window_id): v for v in ventanas}
        self.monitores = list(monitores)
        self.en_frente: Optional[int] = None
        self.pedidos: List[Any] = []
        self.rechaza: Optional[str] = None  # nombre de la operacion que falla
        self.se_cierran = True

    def _resultado(self, operacion: str, ventana: Any) -> PlatformResult:
        self.pedidos.append((operacion, int(ventana.window_id)))
        if self.rechaza == operacion:
            return PlatformResult.failure(PlatformErrorCode.NATIVE_ERROR, "rechazado (falso)")
        return PlatformResult.success(ventana)

    def get_window(self, window_id: int) -> PlatformResult:
        ventana = self.ventanas.get(int(window_id))
        return PlatformResult.success(ventana) if ventana else PlatformResult.failure(
            PlatformErrorCode.WINDOW_GONE, "ya no existe")

    def activate_window(self, window_id: int) -> PlatformResult:
        resultado = self._resultado("activate", self.ventanas[int(window_id)])
        if resultado.ok:
            self.en_frente = int(window_id)
        return resultado

    def is_foreground(self, window_id: int) -> bool:
        return self.en_frente == int(window_id)

    def close_window(self, window_id: int) -> PlatformResult:
        resultado = self._resultado("close", self.ventanas[int(window_id)])
        if resultado.ok and self.se_cierran:
            del self.ventanas[int(window_id)]
        return resultado

    def enumerate_displays(self) -> PlatformResult:
        return PlatformResult.success(list(self.monitores))

    def move_window_to_display(self, window_id: int, display_id: str) -> PlatformResult:
        ventana = self.ventanas[int(window_id)]
        ventana.display_id = display_id
        return self._resultado("move:" + display_id, ventana)

    def maximize_window(self, window_id: int) -> PlatformResult:
        ventana = self.ventanas[int(window_id)]
        ventana.is_maximized = self.rechaza != "maximize"
        return self._resultado("maximize", ventana)

    def restore_window(self, window_id: int) -> PlatformResult:
        ventana = self.ventanas[int(window_id)]
        ventana.is_maximized = False
        return self._resultado("restore", ventana)


class _Servicio:
    """Servicio de lanzamiento: las ventanas de la aplicacion son las que quedan en el escritorio."""

    def __init__(self, escritorio: Any, suyas: Any = ()) -> None:
        self.escritorio = escritorio
        self.suyas = list(suyas)
        self.adapter = SimpleNamespace(_get_desktop=lambda: escritorio)
        self.consultas = 0

    def windows_of(self, app_name: str, include_hidden: bool = False) -> List[WindowInfo]:
        del include_hidden  # en este escritorio todas estan a la vista
        self.consultas += 1
        if app_name != APP or self.escritorio is None:
            return []
        return [self.escritorio.ventanas[i] for i in self.suyas if i in self.escritorio.ventanas]

    def window_of(self, app_name: str) -> Optional[WindowInfo]:
        ventanas = self.windows_of(app_name)
        return ventanas[0] if ventanas else None

    def close(self, app_name: str, only_owned: bool = True) -> Any:
        assert only_owned is False  # el usuario pide cerrar la aplicacion, no solo lo que abrio JARVIS
        for ventana in self.windows_of(app_name):
            self.escritorio.close_window(int(ventana.window_id))
        return SimpleNamespace(success=True)


@pytest.fixture
def montar(monkeypatch):
    """Sustituye el servicio de lanzamiento del modulo por uno doble; sin esperas reales."""
    def fijar(escritorio: Any, suyas: Any = ()) -> _Servicio:
        servicio = _Servicio(escritorio, suyas)
        monkeypatch.setattr(applications_core, "_launch_service_for_open", lambda: servicio)
        monkeypatch.setattr(applications_core.time, "sleep", lambda segundos: None)
        return servicio

    return fijar


def _nadie_termina_procesos(monkeypatch) -> None:
    def no_debe_llamarse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no se termina ningun proceso: %r" % (args,))

    monkeypatch.setattr(applications_core.subprocess, "run", no_debe_llamarse)


# ---------------------------------------------------------------------------
# Activar
# ---------------------------------------------------------------------------


def test_activar_trae_al_frente_la_ventana_de_la_aplicacion(montar):
    escritorio = _Escritorio([_ventana(1), _ventana(2)])
    montar(escritorio, suyas=[2])

    assert activate_application(APP) == f"Aplicaci\u00f3n {APP} en primer plano"
    assert escritorio.pedidos == [("activate", 2)]


def test_sin_ventana_identificada_activar_falla_sin_tocar_nada(montar):
    escritorio = _Escritorio([_ventana(1)])
    montar(escritorio, suyas=[])

    with pytest.raises(RuntimeError, match="ninguna ventana de Editor"):
        activate_application(APP)
    assert escritorio.pedidos == []


def test_si_el_sistema_no_deja_activar_la_accion_falla(montar):
    escritorio = _Escritorio([_ventana(1)])
    escritorio.rechaza = "activate"
    montar(escritorio, suyas=[1])

    with pytest.raises(RuntimeError, match="al frente"):
        activate_application(APP)


def test_activar_sin_nombre_es_un_error_de_argumentos(montar):
    montar(_Escritorio([]))

    with pytest.raises(ValueError, match="vacio"):
        activate_application("  ")


@pytest.mark.parametrize("rechaza", [None, "activate"])
def test_abrir_lo_que_ya_esta_abierto_lo_trae_al_frente(montar, rechaza):
    """Aunque el sistema no deje traerla, la aplicacion sigue abierta: no es un fallo."""
    escritorio = _Escritorio([_ventana(1)])
    escritorio.rechaza = rechaza
    servicio = montar(escritorio, suyas=[1])
    servicio.open = lambda nombre: SimpleNamespace(  # type: ignore[attr-defined]
        success=True, reused_existing=True, window=escritorio.ventanas[1], window_verified=True, app_name=nombre)

    assert "ya esta abierta" in open_application(APP)
    assert escritorio.pedidos == [("activate", 1)]


# ---------------------------------------------------------------------------
# Cerrar
# ---------------------------------------------------------------------------


def test_cerrar_pide_el_cierre_a_las_ventanas_de_la_aplicacion_y_a_ninguna_otra(montar, monkeypatch):
    _nadie_termina_procesos(monkeypatch)
    escritorio = _Escritorio([_ventana(1), _ventana(2), _ventana(3)])
    montar(escritorio, suyas=[1, 3])

    assert close_application(APP) == f"Aplicaci\u00f3n {APP} cerrada exitosamente"
    assert escritorio.pedidos == [("close", 1), ("close", 3)]
    assert list(escritorio.ventanas) == [2]


def test_si_una_ventana_no_se_cierra_no_se_fuerza_y_se_dice(montar, monkeypatch):
    _nadie_termina_procesos(monkeypatch)
    escritorio = _Escritorio([_ventana(1)])
    escritorio.se_cierran = False  # la aplicacion pregunta si guarda
    montar(escritorio, suyas=[1])
    monkeypatch.setattr(applications_core, "_CLOSE_WAIT_SECONDS", 0.0)  # sin esperar de verdad

    with pytest.raises(RuntimeError, match="no pudo confirmarse cerrada"):
        close_application(APP)
    assert list(escritorio.ventanas) == [1]


def test_si_tras_cerrar_sus_ventanas_el_proceso_sigue_vivo_se_termina(montar, monkeypatch):
    # Aplicaciones que se quedan en la bandeja; en macOS, casi todas.
    ordenes: List[Any] = []
    escritorio = _Escritorio([_ventana(1)])
    montar(escritorio, suyas=[1])
    monkeypatch.setattr(applications_core, "_CLOSE_WAIT_SECONDS", 0.0)  # sin esperar de verdad
    monkeypatch.setattr(applications_core, "is_application_open", lambda nombre: True)
    monkeypatch.setattr(
        applications_core.subprocess, "run",
        lambda orden, *args, **kwargs: ordenes.append(orden) or SimpleNamespace(stdout="", returncode=1),
    )

    assert close_application(APP) == f"Aplicaci\u00f3n {APP} cerrada exitosamente"
    assert escritorio.pedidos == [("close", 1)]
    assert ordenes  # despues se termino el proceso


@pytest.mark.parametrize("ejecutable", ["explorer.exe", "C:\\Windows\\explorer.exe", "Finder", "python.exe", "python3.14"])
def test_ni_el_escritorio_ni_jarvis_se_terminan_al_cerrar_una_aplicacion(montar, monkeypatch, ejecutable):
    """Sin explorer.exe desaparecen la barra de tareas y el escritorio."""
    _nadie_termina_procesos(monkeypatch)
    escritorio = _Escritorio([_ventana(1)])
    servicio = montar(escritorio, suyas=[1])
    monkeypatch.setattr(applications_core, "_CLOSE_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(applications_core, "is_application_open", lambda nombre: True)  # el proceso sigue vivo
    monkeypatch.setattr(applications_core, "get_application_manager", lambda: SimpleNamespace(
        get_application=lambda nombre: SimpleNamespace(name=APP, executable=ejecutable, url=None)))

    assert close_application(APP) == f"Aplicaci\u00f3n {APP} cerrada exitosamente"  # se cierran sus ventanas

    servicio.suyas = []
    with pytest.raises(RuntimeError, match="ninguna ventana que cerrar"):
        close_application(APP)


@pytest.mark.parametrize("suyas, abierto", [([], False), ([1], True)])
def test_el_explorador_esta_abierto_si_hay_una_carpeta_a_la_vista(montar, monkeypatch, suyas, abierto):
    """Su proceso siempre esta en marcha: no dice nada."""
    _nadie_termina_procesos(monkeypatch)  # tampoco se preguntan los procesos
    montar(_Escritorio([_ventana(1)]), suyas=suyas)
    explorador = SimpleNamespace(name=APP, executable="explorer.exe", url=None)

    assert applications_core._proceso_de_aplicacion_activo(explorador, APP) is abierto


def test_una_pagina_del_navegador_sin_ventana_identificada_no_termina_el_navegador(montar, monkeypatch):
    _nadie_termina_procesos(monkeypatch)
    montar(_Escritorio([_ventana(1)]), suyas=[])
    pagina = SimpleNamespace(name=APP, executable="chrome.exe", url="https://example.com")
    monkeypatch.setattr(
        applications_core, "get_application_manager",
        lambda: SimpleNamespace(get_application=lambda nombre: pagina),
    )

    with pytest.raises(RuntimeError, match="navegador"):
        close_application(APP)


def test_sin_ventana_identificada_se_cierra_por_proceso_como_antes(montar, monkeypatch):
    ordenes: List[Any] = []
    escritorio = _Escritorio([_ventana(1)])
    montar(escritorio, suyas=[])
    monkeypatch.setattr(
        applications_core.subprocess, "run",
        # Ni tasklist (stdout) ni pgrep (returncode) encuentran ya el proceso.
        lambda orden, *args, **kwargs: ordenes.append(orden) or SimpleNamespace(stdout="", returncode=1),
    )

    close_application(APP)

    assert ordenes  # se uso el cierre por proceso
    assert escritorio.pedidos == []


# ---------------------------------------------------------------------------
# Esperar
# ---------------------------------------------------------------------------


class _Reloj:
    """Reloj que avanza solo cuando se duerme."""

    def __init__(self) -> None:
        self.ahora = 0.0
        self.sleeps: List[float] = []

    def clock(self) -> float:
        return self.ahora

    def sleep(self, segundos: float) -> None:
        self.sleeps.append(segundos)
        self.ahora += segundos


@pytest.fixture
def cerrada(monkeypatch):
    """El catalogo dice que la aplicacion no tiene proceso: solo cuentan sus ventanas."""
    monkeypatch.setattr(applications_core, "is_application_open", lambda nombre: False)


def test_si_ya_esta_en_el_estado_no_se_espera(montar, cerrada):
    reloj = _Reloj()
    montar(_Escritorio([_ventana(1)]), suyas=[1])

    dicho = wait_for_application_state(APP, "ready", timeout=5, sleep=reloj.sleep, clock=reloj.clock)

    assert dicho == f"Aplicaci\u00f3n {APP} est\u00e1 en estado ready"
    assert reloj.sleeps == []


def test_espera_hasta_que_aparece_la_ventana(montar, cerrada):
    reloj = _Reloj()
    servicio = montar(_Escritorio([_ventana(1)]), suyas=[])
    original = servicio.windows_of

    def aparece_al_tercer_sondeo(nombre: str) -> List[WindowInfo]:
        if servicio.consultas >= 2:
            servicio.suyas = [1]
        return original(nombre)

    servicio.windows_of = aparece_al_tercer_sondeo  # type: ignore[method-assign]

    wait_for_application_state(APP, "ready", timeout=5, poll=0.5, sleep=reloj.sleep, clock=reloj.clock)

    assert reloj.sleeps == [0.5, 0.5]


def test_si_no_llega_al_estado_se_agota_el_tiempo(montar, cerrada):
    reloj = _Reloj()
    montar(_Escritorio([_ventana(1)]), suyas=[])

    with pytest.raises(RuntimeError, match="agotado"):
        wait_for_application_state(APP, "open", timeout=2, poll=0.5, sleep=reloj.sleep, clock=reloj.clock)
    assert reloj.sleeps == [0.5, 0.5, 0.5, 0.5]


def test_un_estado_que_no_existe_falla_sin_esperar(montar, cerrada):
    reloj = _Reloj()
    montar(_Escritorio([]))

    with pytest.raises(RuntimeError, match="Estado no reconocido"):
        wait_for_application_state(APP, "volando", timeout=5, sleep=reloj.sleep, clock=reloj.clock)
    assert reloj.sleeps == []


def test_activa_exige_que_la_ventana_este_en_primer_plano(montar, cerrada):
    reloj = _Reloj()
    escritorio = _Escritorio([_ventana(1)])
    montar(escritorio, suyas=[1])

    with pytest.raises(RuntimeError, match="agotado"):
        wait_for_application_state(APP, "active", timeout=1, poll=0.5, sleep=reloj.sleep, clock=reloj.clock)

    escritorio.en_frente = 1
    assert "active" in wait_for_application_state(APP, "active", timeout=1, sleep=reloj.sleep, clock=reloj.clock)


def test_cerrada_es_no_tener_ni_proceso_ni_ventanas(montar, cerrada):
    reloj = _Reloj()
    montar(_Escritorio([_ventana(1)]), suyas=[])

    assert "closed" in wait_for_application_state(APP, "closed", timeout=1, sleep=reloj.sleep, clock=reloj.clock)


# ---------------------------------------------------------------------------
# Mover y maximizar por el contrato de escritorio (fuera de Windows)
# ---------------------------------------------------------------------------


@pytest.fixture
def por_contrato(monkeypatch):
    monkeypatch.setattr(applications_core, "_window_actions_by_contract", lambda: True)


def test_mover_lleva_la_ventana_al_monitor_pedido_en_orden_visual(montar, por_contrato):
    # Enumerados al reves: "la 2" es la segunda de izquierda a derecha.
    escritorio = _Escritorio([_ventana(1)], [_monitor("derecha", 1920.0), _monitor("izquierda", 0.0, True)])
    montar(escritorio, suyas=[1])

    resultado = move_application_to_monitor(APP, 2)

    assert (resultado["moved"], resultado["verified"], resultado["window_identified"]) == (True, True, True)
    assert resultado["monitor"]["display_id"] == "derecha"
    assert escritorio.pedidos == [("move:derecha", 1)]


def test_mover_a_un_monitor_que_no_existe_no_mueve_nada(montar, por_contrato):
    escritorio = _Escritorio([_ventana(1)], [_monitor("unico", 0.0, True)])
    montar(escritorio, suyas=[1])

    resultado = move_application_to_monitor(APP, 3)

    assert (resultado["moved"], resultado["monitor"]) == (False, None)
    assert "Monitor 3 no encontrado" in resultado["error"]
    assert escritorio.pedidos == []


def test_mover_y_maximizar_sin_ventana_identificada_no_tocan_nada(montar, por_contrato):
    escritorio = _Escritorio([_ventana(1)], [_monitor("unico", 0.0, True)])
    montar(escritorio, suyas=[])

    movida = move_application_to_monitor(APP, 1)
    maximizada = maximize_or_restore_application(APP)

    assert (movida["window_identified"], maximizada["window_identified"]) == (False, False)
    assert "No se encontro ventana" in movida["error"]
    assert escritorio.pedidos == []


def test_maximizar_y_restaurar_por_el_contrato(montar, por_contrato):
    escritorio = _Escritorio([_ventana(1)])
    montar(escritorio, suyas=[1])

    maximizada = maximize_or_restore_application(APP, maximize=True)
    otra_vez = maximize_or_restore_application(APP, maximize=True)
    restaurada = maximize_or_restore_application(APP, maximize=False)

    assert (maximizada["maximized"], maximizada["verified"], maximizada["already_in_target_state"]) == (
        True, True, False)
    assert otra_vez["already_in_target_state"] is True
    assert (restaurada["restored"], restaurada["maximized"], restaurada["verified"]) == (True, False, True)
    assert escritorio.pedidos == [("maximize", 1), ("restore", 1)]


def test_si_el_sistema_no_deja_maximizar_se_dice_y_no_se_da_por_hecho(montar, por_contrato):
    escritorio = _Escritorio([_ventana(1)])
    escritorio.rechaza = "maximize"
    montar(escritorio, suyas=[1])

    resultado = maximize_or_restore_application(APP)

    assert (resultado["maximized"], resultado["verified"]) == (False, False)
    assert "No se pudo maximizar" in resultado["error"]
