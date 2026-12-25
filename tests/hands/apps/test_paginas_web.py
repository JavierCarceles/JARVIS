# -*- coding: utf-8 -*-
"""
Paginas del catalogo (YouTube, Gmail): se abren por su direccion en el navegador
predeterminado. Antes se lanzaba "chrome.exe" a secas y, con Chrome ya abierto,
JARVIS daba la pagina por abierta sin hacer nada.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List

import pytest

from src.core.operation_errors import IdempotencyRegistry
from src.hands.actions.executor import Executor
from src.hands.apps import applications_core
from src.hands.apps.application_preflight import ApplicationPreflight
from src.hands.apps.platform_launch import (
    TARGET_URL,
    ApplicationLaunchAdapter,
    ApplicationLaunchService,
    LaunchTarget,
    hosted_in_browser,
)


def _app(nombre: str = "YouTube", ejecutable: Any = None, url: Any = "https://www.youtube.com", tipo: str = "video") -> Any:
    return SimpleNamespace(
        name=nombre, type=tipo, metadata={"entity_id": nombre.lower()}, executable=ejecutable, url=url,
        login_required=False, preflight_requirements=[], get_capability=lambda capacidad: None)


@pytest.mark.parametrize("app, es_pagina", [
    (_app(), True),
    (_app(ejecutable="chrome.exe"), True),
    (_app("Chrome", "chrome", "https://chrome.google.com", "browser"), False),
    (_app("Spotify", "spotify.exe", "https://spotify.com"), False),
    (_app("Paint", "mspaint.exe", None), False),
    (None, False),
])
def test_que_es_una_pagina(app, es_pagina):
    assert hosted_in_browser(app) is es_pagina


@pytest.mark.parametrize("ejecutable", [None, "chrome.exe"])
def test_una_pagina_se_abre_por_su_direccion_aunque_el_navegador_ya_este_abierto(ejecutable):
    servicio = ApplicationLaunchService(
        adapter=ApplicationLaunchAdapter(desktop=None),
        preflight=SimpleNamespace(check=lambda datos: {"allowed": True, "reason": "ok", "blocked_by": None}),
        is_open_checker=lambda nombre, app: True,
        registry=IdempotencyRegistry(),
    )
    plan = servicio._plan_catalog_app("youtube", _app(ejecutable=ejecutable))
    assert isinstance(plan, LaunchTarget)
    assert (plan.target_type, plan.target) == (TARGET_URL, "https://www.youtube.com")


def test_el_preflight_no_busca_el_ejecutable_del_navegador_de_una_pagina():
    datos = ApplicationLaunchService.catalog_preflight_dict(_app(ejecutable="chrome.exe"))
    assert datos["executable"] is None
    assert ApplicationPreflight()._check_macos_application(datos, False, None, None)["allowed"] is True
    assert ApplicationLaunchService.catalog_preflight_dict(_app("Spotify", "spotify.exe"))["executable"] == "spotify.exe"


@pytest.fixture
def catalogo(monkeypatch) -> List[str]:
    """Catalogo con YouTube y un sistema en el que todo proceso esta en marcha; anota lo consultado."""
    consultados: List[str] = []
    monkeypatch.setattr(applications_core, "get_application_manager", lambda: SimpleNamespace(
        get_application=lambda nombre: _app(ejecutable="chrome.exe") if nombre == "YouTube" else None))
    monkeypatch.setattr(
        applications_core, "_is_process_running", lambda nombre: consultados.append(nombre) or True)
    return consultados


def test_que_el_navegador_este_abierto_no_dice_nada_de_la_pagina(catalogo):
    assert applications_core._proceso_de_aplicacion_activo(_app(ejecutable="chrome.exe"), "YouTube") is False
    assert catalogo == []


@pytest.mark.parametrize("tipo, consta_abierta", [("open_application", False), ("close_application", True)])
def test_un_objetivo_sobre_una_pagina_siempre_se_ejecuta_y_no_se_finge_su_verificacion(catalogo, tipo, consta_abierta):
    ejecutor = Executor()
    objetivo = SimpleNamespace(type=tipo, target="YouTube", description="abrir YouTube", constraints=[])
    assert ejecutor._observe_goal_application(objetivo) is consta_abierta
    assert ejecutor.current_state.application_states["YouTube"]["open"] is consta_abierta
    assert ejecutor._goal_verified(objetivo) is None
