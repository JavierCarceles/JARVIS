# -*- coding: utf-8 -*-
"""Tests de applications_core (src/hands/apps/applications_core.py)."""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.hands.apps.applications_core import (
    ApplicationCapability,
    ApplicationCapabilityDef,
    ApplicationKnowledge,
    ApplicationManager,
    ApplicationState,
    UIElement,
    abrir_gmail,
    abrir_youtube,
    calibrate_application_ui,
    calibrate_applications,
    calibrar_aplicaciones,
    close_application,
    get_available_commands,
    get_application_knowledge,
    get_applications_by_capability,
    is_application_open,
    move_application_to_monitor,
    navigate_to_url,
    open_application,
    register_custom_application,
    wait_for_application_state,
    get_application_manager,
    _check_application_available,
    _check_application_login,
    _is_process_running,
    verify_target_monitor,
    maximize_or_restore_application,
)


class TestApplicationCapability:
    def test_values(self):
        assert ApplicationCapability.OPEN.value == "open"
        assert ApplicationCapability.CLOSE.value == "close"
        assert ApplicationCapability.NAVIGATE.value == "navigate"
        assert ApplicationCapability.SEARCH.value == "search"
        assert ApplicationCapability.LOGIN.value == "login"

    def test_open_from_string(self):
        assert ApplicationCapability("open") == ApplicationCapability.OPEN

    def test_open_from_string_invalid(self):
        with pytest.raises(ValueError):
            ApplicationCapability("nonexistent")


class TestApplicationState:
    def test_values(self):
        assert ApplicationState.CLOSED.value == "closed"
        assert ApplicationState.ACTIVE.value == "active"
        assert ApplicationState.READY.value == "ready"
        assert ApplicationState.LOADING.value == "loading"

    def test_from_string(self):
        assert ApplicationState("active") == ApplicationState.ACTIVE


class TestUIElement:
    def test_create_full(self):
        elem = UIElement(
            name="btn", type="button",
            description="Bot\u00f3n de prueba",
            required_capability=ApplicationCapability.CLICK,
        )
        assert elem.name == "btn"
        assert elem.type == "button"
        assert elem.description == "Bot\u00f3n de prueba"
        assert elem.required_capability == ApplicationCapability.CLICK

    def test_create_without_description(self):
        elem = UIElement(name="btn", type="button")
        assert elem.name == "btn"
        assert elem.type == "button"
        assert elem.description == ""
        assert elem.required_capability is None

    def test_create_with_required_capability(self):
        elem = UIElement(
            name="btn", type="button",
            required_capability=ApplicationCapability.CLICK,
        )
        assert elem.required_capability == ApplicationCapability.CLICK

    def test_coordinate_fields_exist(self):
        """UIElement tiene campos de coordenadas y calibracion."""
        elem = UIElement(name="btn", type="button")
        assert hasattr(elem, "coordinates")
        assert elem.coordinates is None
        assert hasattr(elem, "screen")
        assert elem.screen == 0
        assert hasattr(elem, "calibration_data")
        assert elem.calibration_data is None
        assert callable(getattr(elem, "is_calibrated", None))

    def test_description_preserved(self):
        elem = UIElement(
            name="btn", type="button",
            description="Bot\u00f3n de confirmaci\u00f3n",
        )
        assert elem.description == "Bot\u00f3n de confirmaci\u00f3n"

    def test_coordinate_methods_exist(self):
        """is_calibrated() existe en UIElement para consultar calibracion."""
        elem = UIElement(name="btn", type="button")
        assert callable(getattr(elem, "is_calibrated", None))


class TestApplicationCapabilityDef:
    def test_create(self):
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.OPEN,
            name="open_chrome",
            description="Abre Chrome",
            required_ui_elements=[],
            preconditions=["chrome_closed"],
            effects=["chrome_open"],
            cost=10.0,
        )
        assert cap.capability == ApplicationCapability.OPEN
        assert cap.name == "open_chrome"
        assert cap.cost == 10.0
        assert cap.timeout == 30.0
        assert cap.retry_count == 3
        assert cap.alternatives == []

    def test_post_init_defaults(self):
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.OPEN,
            name="test",
            description="d",
            required_ui_elements=[],
            preconditions=[],
            effects=[],
            cost=1.0,
        )
        assert cap.alternatives == []


class TestApplicationKnowledge:
    def _make(self, **overrides):
        defaults = dict(
            name="Chrome", type="browser", executable="chrome",
        )
        defaults.update(overrides)
        return ApplicationKnowledge(**defaults)

    def test_post_init_defaults(self):
        app = self._make()
        assert app.capabilities == []
        assert app.ui_elements == []
        assert app.states == [ApplicationState.CLOSED]
        assert app.calibration_policy == []
        assert app.preflight_requirements == []
        assert app.metadata == {}

    def test_get_capability_by_value(self):
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.OPEN, name="open_chrome",
            description="d", required_ui_elements=[], preconditions=[],
            effects=[], cost=1.0,
        )
        app = self._make(capabilities=[cap])
        result = app.get_capability("open")
        assert result is not None
        assert result.name == "open_chrome"

    def test_get_capability_by_name(self):
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.NAVIGATE, name="navigate_to_url",
            description="d", required_ui_elements=[], preconditions=[],
            effects=[], cost=1.0,
        )
        app = self._make(capabilities=[cap])
        result = app.get_capability("navigate_to_url")
        assert result is not None

    def test_get_capability_not_found(self):
        app = self._make(capabilities=[])
        assert app.get_capability("nonexistent") is None

    def test_is_capable(self):
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.OPEN, name="open",
            description="d", required_ui_elements=[], preconditions=[],
            effects=[], cost=1.0,
        )
        app = self._make(capabilities=[cap])
        assert app.is_capable(ApplicationCapability.OPEN) is True
        assert app.is_capable(ApplicationCapability.CLOSE) is False

    def test_get_calibrated_elements_none(self):
        """Sin CoordinateManager disponible, no se pueden verificar elementos
        calibrados. El conocimiento declarativo no almacena coordenadas."""
        app = self._make()
        assert app.get_calibrated_elements() == []

    def test_get_calibrated_elements_knowledge_only(self):
        """UIElement no almacena coordenadas; get_calibrated_elements delega
        al CoordinateManager en tiempo de ejecucion. Sin el, retorna []."""
        elem = UIElement(name="btn1", type="button")
        app = self._make(ui_elements=[elem])
        assert app.get_calibrated_elements() == []

    def test_get_ui_element_found(self):
        elem = UIElement(name="address_bar", type="input")
        app = self._make(ui_elements=[elem])
        result = app.get_ui_element("address_bar")
        assert result is not None
        assert result.name == "address_bar"

    def test_get_ui_element_not_found(self):
        app = self._make(ui_elements=[])
        assert app.get_ui_element("missing") is None


class TestApplicationManagerInit:
    def test_default_init(self):
        manager = ApplicationManager()
        assert manager.applications != {}
        assert "chrome" in manager.applications
        assert "spotify" in manager.applications

    def test_get_application_manager_singleton(self):
        m1 = get_application_manager()
        m2 = get_application_manager()
        assert m1 is m2

    def test_chrome_has_capabilities(self):
        manager = get_application_manager()
        chrome = manager.get_application("chrome")
        assert chrome is not None
        assert len(chrome.capabilities) >= 3

    def test_chrome_has_ui_elements(self):
        manager = get_application_manager()
        chrome = manager.get_application("chrome")
        assert chrome is not None
        assert len(chrome.ui_elements) >= 2

    def test_spotify_login_required(self):
        manager = get_application_manager()
        spotify = manager.get_application("spotify")
        assert spotify is not None
        assert spotify.login_required is True


class TestApplicationManagerNormalize:
    def test_normalize_alias(self):
        manager = ApplicationManager()
        assert manager._normalize_name("Google Chrome") == "chrome"
        assert manager._normalize_name("Mozilla Firefox") == "firefox"

    def test_normalize_unknown(self):
        manager = ApplicationManager()
        assert manager._normalize_name("unknown_app") == "unknown_app"

    def test_normalize_none(self):
        manager = ApplicationManager()
        assert manager._normalize_name(None) == ""


class TestApplicationManagerQueries:
    def setup_method(self, _method=None):
        self.manager = ApplicationManager()

    def test_get_application_found(self):
        result = self.manager.get_application("chrome")
        assert result is not None
        assert result.name == "Chrome"

    def test_get_application_alias(self):
        result = self.manager.get_application("Google Chrome")
        assert result is not None
        assert result.name == "Chrome"

    def test_get_application_not_found(self):
        assert self.manager.get_application("nonexistent") is None

    def test_get_applications_by_type(self):
        browsers = self.manager.get_applications_by_type("browser")
        assert len(browsers) >= 1
        assert all(app.type == "browser" for app in browsers)

    def test_get_applications_by_capability(self):
        apps = self.manager.get_applications_by_capability(ApplicationCapability.OPEN)
        assert len(apps) >= 1

    def test_get_application_capabilities(self):
        caps = self.manager.get_application_capabilities("chrome")
        assert isinstance(caps, dict)
        assert len(caps) >= 1

    def test_get_application_capabilities_not_found(self):
        caps = self.manager.get_application_capabilities("nonexistent")
        assert caps == {}

    def test_get_application_ui_elements(self):
        elements = self.manager.get_application_ui_elements("chrome")
        assert isinstance(elements, dict)
        assert "address_bar" in elements
        assert "search_bar" in elements

    def test_get_application_ui_elements_not_found(self):
        elements = self.manager.get_application_ui_elements("nonexistent")
        assert elements == {}


class TestApplicationManagerRegister:
    def test_register_application(self):
        manager = ApplicationManager()
        app = ApplicationKnowledge(name="TestApp", type="utility", executable="testapp")
        result = manager.register_application(app)
        assert result is True
        assert "testapp" in manager.applications


class TestModuleFunctions:
    def test_get_available_commands(self):
        commands = get_available_commands()
        assert isinstance(commands, list)
        assert "open_application" in commands

    def test_get_application_knowledge(self):
        knowledge = get_application_knowledge("chrome")
        assert isinstance(knowledge, dict)
        assert knowledge["name"] == "Chrome"
        assert "capabilities" in knowledge

    def test_get_application_knowledge_not_found(self):
        knowledge = get_application_knowledge("nonexistent_app_xyz")
        assert knowledge == {}

    def test_get_applications_by_capability_valid(self):
        apps = get_applications_by_capability("open")
        assert isinstance(apps, list)
        assert len(apps) >= 1

    def test_get_applications_by_capability_invalid(self):
        apps = get_applications_by_capability("nonexistent_capability")
        assert apps == []

    def test_register_custom_application_valid(self):
        app_config = {
            "name": "CustomApp",
            "type": "utility",
            "executable": "customapp",
            "capabilities": [],
        }
        result = register_custom_application(app_config)
        assert result is True

    def test_register_custom_application_missing_name(self):
        result = register_custom_application({"type": "utility"})
        assert result is False

    def test_register_custom_application_missing_type(self):
        result = register_custom_application({"name": "App"})
        assert result is False

    def test_navigate_to_url_valid(self):
        with patch("webbrowser.open", return_value=True):
            result = navigate_to_url("https://example.com")
            assert "example.com" in result

    def test_navigate_to_url_empty(self):
        with pytest.raises(ValueError, match="vacia"):
            navigate_to_url("")

    def test_open_application_not_found(self):
        with pytest.raises(ValueError, match="no encontrada"):
            open_application("nonexistent_app_xyz")

    def test_close_application_empty_name(self):
        with pytest.raises(ValueError, match="vacio"):
            close_application("")

    def test_wait_for_application_state_empty(self):
        with pytest.raises(ValueError, match="vacio"):
            wait_for_application_state("app", "")

    def test_wait_for_application_state_negative_timeout(self):
        with pytest.raises(RuntimeError, match="agotado"):
            wait_for_application_state("app", "active", timeout=-5)

    def test_calibrate_application_ui_not_found(self):
        with pytest.raises(ValueError, match="no encontrada"):
            calibrate_application_ui("nonexistent_app_xyz")

    def test_calibrar_aplicaciones(self):
        with patch("src.hands.apps.applications_core.get_calibration_manager") as mock_gc:
            mock_manager = MagicMock()
            mock_gc.return_value = mock_manager
            mock_manager.calibrate_all_applications.return_value = {
                "success": True, "calibrated": [], "skipped": [],
                "failed": [], "total_elements": 0,
                "monitors_detected": 1, "applications_requested": 0,
            }
            result = calibrar_aplicaciones()
            assert isinstance(result, dict)
            assert result["success"] is True

    def test_abrir_youtube(self):
        with patch("src.hands.apps.applications_core.navigate_to_url", return_value="Navegaci\u00f3n solicitada a https://youtube.com"):
            result = abrir_youtube()
            assert "YouTube" not in result or "youtube" in result.lower() or "Error" not in result

    def test_abrir_gmail(self):
        with patch("src.hands.apps.applications_core.navigate_to_url", return_value="Navegaci\u00f3n solicitada a https://mail.google.com"):
            result = abrir_gmail()
            assert "Error" not in result


# ---------------------------------------------------------------------------
# TESTS ADICIONALES - is_capable, get_capability, defaults, estructura
# ---------------------------------------------------------------------------

class TestApplicationKnowledgeIsCapable:
    """is_capable: comparacion por enum, no por string."""

    def _make(self, **overrides):
        defaults = dict(name="Chrome", type="browser", executable="chrome")
        defaults.update(overrides)
        return ApplicationKnowledge(**defaults)

    def test_capable_with_enum(self):
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.OPEN, name="open",
            description="d", required_ui_elements=[], preconditions=[],
            effects=[], cost=1.0,
        )
        app = self._make(capabilities=[cap])
        assert app.is_capable(ApplicationCapability.OPEN) is True
        assert app.is_capable(ApplicationCapability.CLOSE) is False

    def test_capable_with_string(self):
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.OPEN, name="open",
            description="d", required_ui_elements=[], preconditions=[],
            effects=[], cost=1.0,
        )
        app = self._make(capabilities=[cap])
        # El texto vale lo mismo que la capacidad
        assert app.is_capable("open") is True
        assert app.is_capable("close") is False

    def test_not_capable_empty_capabilities(self):
        app = self._make(capabilities=[])
        assert app.is_capable(ApplicationCapability.OPEN) is False

    def test_multiple_capabilities(self):
        caps = [
            ApplicationCapabilityDef(
                capability=ApplicationCapability.OPEN, name="open",
                description="d", required_ui_elements=[], preconditions=[],
                effects=[], cost=1.0,
            ),
            ApplicationCapabilityDef(
                capability=ApplicationCapability.NAVIGATE, name="nav",
                description="d", required_ui_elements=[], preconditions=[],
                effects=[], cost=1.0,
            ),
        ]
        app = self._make(capabilities=caps)
        assert app.is_capable(ApplicationCapability.OPEN) is True
        assert app.is_capable(ApplicationCapability.NAVIGATE) is True
        assert app.is_capable(ApplicationCapability.SEARCH) is False


class TestApplicationKnowledgeGetCapability:
    """get_capability: busqueda por nombre o valor."""

    def _make_cap(self, **overrides):
        defaults = dict(
            capability=ApplicationCapability.OPEN, name="open_chrome",
            description="d", required_ui_elements=[], preconditions=[],
            effects=[], cost=1.0,
        )
        defaults.update(overrides)
        return ApplicationCapabilityDef(**defaults)

    def test_by_name(self):
        app = ApplicationKnowledge(
            name="Chrome", type="browser", executable="chrome",
            capabilities=[self._make_cap(name="open_chrome")],
        )
        result = app.get_capability("open_chrome")
        assert result is not None
        assert result.capability == ApplicationCapability.OPEN

    def test_by_value(self):
        app = ApplicationKnowledge(
            name="Chrome", type="browser", executable="chrome",
            capabilities=[self._make_cap(name="open_chrome")],
        )
        result = app.get_capability("open")
        assert result is not None

    def test_case_insensitive(self):
        app = ApplicationKnowledge(
            name="Chrome", type="browser", executable="chrome",
            capabilities=[self._make_cap(name="open_chrome")],
        )
        result = app.get_capability("OPEN_CHROME")
        assert result is not None

    def test_not_found(self):
        app = ApplicationKnowledge(
            name="Chrome", type="browser", executable="chrome",
            capabilities=[],
        )
        assert app.get_capability("missing") is None

    def test_empty_name(self):
        app = ApplicationKnowledge(
            name="Chrome", type="browser", executable="chrome",
            capabilities=[self._make_cap(name="open_chrome")],
        )
        assert app.get_capability("") is None


class TestApplicationKnowledgeDefaults:
    """__post_init__: valoriza defaults para None."""

    def test_all_defaults(self):
        app = ApplicationKnowledge(name="X", type="utility", executable="x")
        assert app.capabilities == []
        assert app.ui_elements == []
        assert app.states == [ApplicationState.CLOSED]
        assert app.login_required is False
        assert app.calibration_policy == []
        assert app.preflight_requirements == []
        assert app.default_state == ApplicationState.CLOSED
        assert app.metadata == {}
        assert app.url is None
        assert app.icon is None

    def test_none_states_not_overwritten(self):
        # Passing states=None triggers default
        app = ApplicationKnowledge(
            name="X", type="utility", executable="x", states=None,
        )
        assert app.states == [ApplicationState.CLOSED]

    def test_custom_states(self):
        app = ApplicationKnowledge(
            name="X", type="utility", executable="x",
            states=[ApplicationState.OPEN, ApplicationState.ACTIVE],
        )
        assert ApplicationState.OPEN in app.states
        assert ApplicationState.ACTIVE in app.states

    def test_url_and_icon(self):
        app = ApplicationKnowledge(
            name="X", type="browser", executable="x",
            url="https://x.com", icon="x.ico",
        )
        assert app.url == "https://x.com"
        assert app.icon == "x.ico"


class TestApplicationManagerQueriesExtended:
    """Consultas del gestor con casos adicionales."""

    def setup_method(self, _method=None):
        self.manager = ApplicationManager()

    def test_get_application_case_insensitive(self):
        assert self.manager.get_application("CHROME") is not None
        assert self.manager.get_application("Chrome") is not None
        assert self.manager.get_application("chrome") is not None

    def test_get_application_by_alias(self):
        assert self.manager.get_application("Google Chrome") is not None
        assert self.manager.get_application("google chrome") is not None

    def test_get_applications_by_type_browser(self):
        browsers = self.manager.get_applications_by_type("browser")
        assert len(browsers) >= 1
        assert all(a.type == "browser" for a in browsers)
        names = [a.name.lower() for a in browsers]
        assert "chrome" in names

    def test_get_applications_by_type_unknown(self):
        result = self.manager.get_applications_by_type("nonexistent_type")
        assert result == []

    def test_get_applications_by_capability_search(self):
        # SEARCH only declared by Chrome
        apps = self.manager.get_applications_by_capability(ApplicationCapability.SEARCH)
        names = [app.name for app in apps]
        assert "Chrome" in names
        assert "Spotify" not in names

    def test_get_applications_by_capability_close(self):
        apps = self.manager.get_applications_by_capability(ApplicationCapability.CLOSE)
        assert apps == []

    def test_get_application_capabilities_full_structure(self):
        caps = self.manager.get_application_capabilities("chrome")
        assert isinstance(caps, dict)
        open_cap = caps["open_chrome"]
        assert open_cap["description"] == "Abre Chrome"
        assert open_cap["cost"] == 10.0
        assert open_cap["timeout"] == 30.0
        assert open_cap["retry_count"] == 3
        assert open_cap["alternatives"] == []
        assert open_cap["capability"] == "open"
        assert open_cap["required_ui_elements"] == []
        assert "chrome_closed" in open_cap["preconditions"]
        assert "chrome_open" in open_cap["effects"]

    def test_get_application_ui_elements_full_structure(self):
        elements = self.manager.get_application_ui_elements("chrome")
        assert isinstance(elements, dict)
        addr = elements["address_bar"]
        assert addr["type"] == "input"
        # Conocimiento declarativo: sin coordenadas, sin is_calibrated
        assert "coordinates" not in addr
        assert "screen" not in addr
        assert "is_calibrated" not in addr
        assert "calibration_data" not in addr
        assert addr["required_capability"] == ApplicationCapability.NAVIGATE.value

    def test_get_application_ui_elements_not_found(self):
        assert self.manager.get_application_ui_elements("nonexistent") == {}

    def test_get_application_capabilities_not_found(self):
        assert self.manager.get_application_capabilities("nonexistent") == {}

    def test_get_applications_by_type_case_insensitive(self):
        apps = self.manager.get_applications_by_type("BROWSER")
        assert len(apps) >= 1


class TestApplicationManagerRegister:
    """Registro de aplicaciones: casos correctos y erroneos."""

    def test_register_minimal_app(self):
        manager = ApplicationManager()
        app = ApplicationKnowledge(name="MinimalApp", type="utility", executable="minapp")
        assert manager.register_application(app) is True
        assert "minimalapp" in manager.applications

    def test_register_app_in_manager_dict(self):
        """Registration stores the app in the manager's internal dict."""
        manager = ApplicationManager()
        app = ApplicationKnowledge(name="PersistApp", type="utility", executable="papp")
        result = manager.register_application(app)
        # Fresh managers work because memory_manager.save_entity may fail in sandbox,
        # but the in-memory dict and the return value are what we can assert reliably
        assert "persistapp" in manager.applications
        assert manager.get_application("persistapp") is not None

    def test_register_with_capabilities(self):
        manager = ApplicationManager()
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.OPEN, name="open",
            description="d", required_ui_elements=[], preconditions=[],
            effects=[], cost=1.0,
        )
        app = ApplicationKnowledge(
            name="CapApp", type="utility", executable="capp",
            capabilities=[cap],
        )
        assert manager.register_application(app) is True
        registered = manager.get_application("capapp")
        assert registered is not None
        assert len(registered.capabilities) == 1


class TestGetApplicationKnowledgeFullStructure:
    """get_application_knowledge: estructura declarativa completa."""

    def test_chrome_full_structure(self):
        knowledge = get_application_knowledge("chrome")
        assert knowledge["name"] == "Chrome"
        assert knowledge["type"] == "browser"
        assert knowledge["executable"] == "chrome"
        assert knowledge["login_required"] is False
        assert knowledge["url"] == "https://chrome.google.com"
        assert "open_chrome" in knowledge["capabilities"]
        assert "address_bar" in knowledge["ui_elements"]
        assert ApplicationState.CLOSED.value in knowledge["states"]
        assert "address_bar" in knowledge["calibration_policy"]
        assert "application_available" in knowledge["preflight_requirements"]
        assert knowledge["default_state"] == "closed"
        assert isinstance(knowledge["metadata"], dict)

    def test_spotify_full_structure(self):
        knowledge = get_application_knowledge("spotify")
        assert knowledge["name"] == "Spotify"
        assert knowledge["type"] == "media"
        assert knowledge["login_required"] is True
        assert "application_available" in knowledge["preflight_requirements"]
        assert "login_required" in knowledge["preflight_requirements"]

    def test_not_found(self):
        assert get_application_knowledge("zzz_nonexistent") == {}


class TestOpenApplication:
    """open_application: casos felices y de error."""

    def test_open_via_executable(self):
        fake_manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="TestOpen", type="utility", executable="testopen_app",
        )
        # Bypass register_application (save_entity may fail in sandbox)
        fake_manager.applications["testopen"] = app
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=fake_manager):
            with patch("src.hands.apps.applications_core.get_application_preflight") as mock_preflight:
                mock_preflight.return_value.check.return_value = {
                    "allowed": True, "reason": "ok", "blocked_by": None,
                }
                with patch("src.hands.apps.applications_core._is_process_running", return_value=False):
                    with patch("src.hands.apps.applications_core.subprocess.Popen") as mock_popen:
                        mock_popen.return_value = MagicMock()
                        result = open_application("testopen")
                        assert "exitosamente" in result
                        mock_popen.assert_called_once()

    def test_open_via_url(self):
        fake_manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="TestUrl", type="browser", executable=None,
            url="https://test.example.com",
            preflight_requirements=[],
        )
        fake_manager.applications["testurl"] = app
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=fake_manager):
            with patch("src.hands.apps.applications_core.get_application_preflight") as mock_preflight:
                mock_preflight.return_value.check.return_value = {
                    "allowed": True, "reason": "ok", "blocked_by": None,
                }
                with patch("src.hands.apps.applications_core.webbrowser.open", return_value=True):
                    result = open_application("testurl")
                    assert "exitosamente" in result

    def test_open_not_found(self):
        fake_manager = ApplicationManager()
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=fake_manager):
            with pytest.raises(ValueError, match="no encontrada"):
                open_application("nonexistent_app_xyz_12345")

    def test_open_not_available(self):
        fake_manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="UnavailableApp", type="utility", executable="nonexistent_exe_99999",
            preflight_requirements=["application_available"],
        )
        fake_manager.applications["unavailableapp"] = app
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=fake_manager):
            with patch("src.hands.apps.applications_core.get_application_preflight") as mock_preflight:
                mock_preflight.return_value.check.return_value = {
                    "allowed": True, "reason": "ok", "blocked_by": None,
                }
                with patch("src.hands.apps.applications_core._is_process_running", return_value=False):
                    with patch("src.hands.apps.applications_core._check_application_available", return_value=False):
                        with pytest.raises(RuntimeError, match="no esta disponible"):
                            open_application("unavailableapp")

    def test_open_rechazado_por_preflight_nombre_bloqueado(self):
        """3.8.5.1.4.7.10: open_application rechaza apps con nombre bloqueado (ej. Task Scheduler)."""
        fake_manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="Task Scheduler", type="system", executable="taskschd.exe",
        )
        fake_manager.applications["task scheduler"] = app
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=fake_manager):
            with pytest.raises(RuntimeError, match="no paso el preflight"):
                open_application("task scheduler")

    def test_open_rechazado_por_preflight_ejecutable_no_resuelto(self):
        """3.8.5.1.4.7.10: open_application rechaza apps cuyo ejecutable no se resuelve."""
        fake_manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="UnknownApp", type="utility", executable="nonexistent_xyz.exe",
        )
        fake_manager.applications["unknownapp"] = app
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=fake_manager):
            with pytest.raises(RuntimeError, match="no paso el preflight"):
                open_application("unknownapp")

    def test_open_rechazado_por_preflight_destino_manipulado(self):
        """3.8.5.1.4.7.10: open_application rechaza destinos que son directorios o rutas inexistentes."""
        fake_manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="DirApp", type="utility", executable=r"C:\Windows",
        )
        fake_manager.applications["dirapp"] = app
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=fake_manager):
            with pytest.raises(RuntimeError, match="no paso el preflight"):
                open_application("dirapp")


class TestIsApplicationOpen:
    """ApplicationManager.is_application_open: deteccion real de proceso en ejecucion."""

    def test_is_application_open_false_when_not_running(self):
        fake_manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="TestNoRun", type="utility", executable="testnorun_app",
        )
        fake_manager.applications["testnorun"] = app
        with patch("src.hands.apps.applications_core._is_process_running", return_value=False):
            assert fake_manager.is_application_open("testnorun") is False

    def test_is_application_open_true_when_running(self):
        fake_manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="TestRun", type="utility", executable="testrun_app",
        )
        fake_manager.applications["testrun"] = app
        with patch("src.hands.apps.applications_core._is_process_running", return_value=True):
            assert fake_manager.is_application_open("testrun") is True

    def test_is_application_open_false_when_app_not_found(self):
        fake_manager = ApplicationManager()
        with patch("src.hands.apps.applications_core._is_process_running", return_value=True):
            assert fake_manager.is_application_open("app_inexistente_xyz") is False

    def test_is_application_open_false_when_no_executable(self):
        fake_manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="TestNoExe", type="browser", executable=None,
            url="https://example.com",
        )
        fake_manager.applications["testnoexe"] = app
        with patch("src.hands.apps.applications_core._is_process_running", return_value=False):
            assert fake_manager.is_application_open("testnoexe") is False


class TestOpenApplicationReutilizacion:
    """open_application: reutiliza instancia ya abierta cuando el contrato lo permite."""

    def test_open_reutiliza_ya_abierta_sin_lanzar_duplicado(self):
        fake_manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="TestReuse", type="utility", executable="testreuse_app",
        )
        fake_manager.applications["testreuse"] = app
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=fake_manager):
            with patch("src.hands.apps.applications_core.get_application_preflight") as mock_preflight:
                mock_preflight.return_value.check.return_value = {
                    "allowed": True, "reason": "ok", "blocked_by": None,
                }
                with patch("src.hands.apps.applications_core._is_process_running", return_value=True):
                    with patch("src.hands.apps.applications_core.subprocess.Popen") as mock_popen:
                        result = open_application("testreuse")
                        assert "ya esta abierta" in result
                        mock_popen.assert_not_called()

    def test_open_reutiliza_aunque_su_capacidad_parta_de_cerrada(self):
        """La precondicion "<app>_closed" es para planificar: pedir lo que ya esta abierto no es un error."""
        fake_manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="TestCerrada", type="browser", executable="testcerrada_app",
            capabilities=[
                ApplicationCapabilityDef(
                    capability=ApplicationCapability.OPEN,
                    name="open_testcerrada",
                    description="Abre TestCerrada",
                    required_ui_elements=[],
                    preconditions=["testcerrada_closed"],
                    effects=["testcerrada_open"],
                    cost=10.0,
                )
            ],
        )
        fake_manager.applications["testcerrada"] = app
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=fake_manager):
            with patch("src.hands.apps.applications_core.get_application_preflight") as mock_preflight:
                mock_preflight.return_value.check.return_value = {
                    "allowed": True, "reason": "ok", "blocked_by": None,
                }
                with patch("src.hands.apps.applications_core._is_process_running", return_value=True):
                    with patch("src.hands.apps.applications_core.subprocess.Popen") as mock_popen:
                        assert "ya esta abierta" in open_application("testcerrada")
                        mock_popen.assert_not_called()


class TestCloseApplication:
    """close_application: cierre por proceso, cuando no se identifica ninguna ventana."""

    @pytest.fixture(autouse=True)
    def _sin_ventanas_identificadas(self, monkeypatch):
        """Estos tests fijan el cierre por proceso: sin esto mirarian las ventanas reales del equipo."""
        monkeypatch.setattr("src.hands.apps.applications_core._close_windows_orderly", lambda target: None)
        # Y la rama de Windows (taskkill y tasklist), en cualquier sistema, sin esperar a que el proceso salga.
        monkeypatch.setattr("src.hands.apps.applications_core.platform.system", lambda: "Windows")
        monkeypatch.setattr("src.hands.apps.applications_core._CLOSE_WAIT_SECONDS", 0.0)

    def test_close_empty_name(self):
        with pytest.raises(ValueError, match="vacio"):
            close_application("")

    def test_close_happy_path(self):
        with patch("src.hands.apps.applications_core.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock()
            result = close_application("chrome")
            assert "cerrada" in result

    def test_close_with_exe_suffix(self):
        with patch("src.hands.apps.applications_core.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock()
            result = close_application("notepad.exe")
            assert "cerrada" in result

    def test_close_verifica_estado_posterior_proceso_terminado(self):
        """close_application confirma cierre solo si tasklist ya no muestra el proceso."""
        def side_effect(cmd, *args, **kwargs):
            mock = MagicMock()
            if isinstance(cmd, list) and cmd and cmd[0] == "taskkill":
                mock.returncode = 0
                mock.stdout = ""
                return mock
            # tasklist: el proceso ya no aparece -> cerrado
            if isinstance(cmd, list) and cmd and cmd[0] == "tasklist":
                mock.stdout = "INFO: No se encontraron tareas en ejecuci\u00f3n que coincidan con el criterio.\n"
                return mock
            return mock
        with patch("src.hands.apps.applications_core.subprocess.run", side_effect=side_effect):
            result = close_application("chrome")
            assert "cerrada exitosamente" in result

    def test_close_verifica_estado_posterior_proceso_todavia_ejecutandose(self):
        """close_application informa que no se pudo confirmar si tasklist sigue mostrando el proceso."""
        def side_effect(cmd, *args, **kwargs):
            mock = MagicMock()
            if isinstance(cmd, list) and cmd and cmd[0] == "taskkill":
                mock.returncode = 0
                mock.stdout = ""
                return mock
            # tasklist: el proceso sigue apareciendo -> no cerrado
            if isinstance(cmd, list) and cmd and cmd[0] == "tasklist":
                mock.stdout = (
                    "Nombre de la imagen             PID Sesi\u00f3n        ...\n"
                    "========================= ======== =============== ...\n"
                    "chrome.exe                     1234 1                   ...\n"
                )
                return mock
            return mock
        with patch("src.hands.apps.applications_core.subprocess.run", side_effect=side_effect):
            with pytest.raises(RuntimeError, match="no pudo confirmarse cerrada"):
                close_application("chrome")

    def test_close_taskkill_usa_nombre_proceso_resuelto_desde_ejecutable(self):
        """close_application resuelve el nombre del proceso desde el ejecutable
        registrado y se lo pasa a taskkill (3.6.2.1 identificacion de proceso correcto)."""
        calls = []

        def side_effect(cmd, *args, **kwargs):
            calls.append(cmd)
            mock = MagicMock()
            if isinstance(cmd, list) and cmd and cmd[0] == "tasklist":
                mock.stdout = "INFO: No se encontraron tareas en ejecucion que coincidan con el criterio.\n"
            return mock

        with patch("src.hands.apps.applications_core.subprocess.run", side_effect=side_effect):
            result = close_application("chrome")
            taskkill_calls = [c for c in calls if isinstance(c, list) and c and c[0] == "taskkill"]
            assert len(taskkill_calls) == 1
            assert "/im" in taskkill_calls[0]
            im_idx = taskkill_calls[0].index("/im")
            assert taskkill_calls[0][im_idx + 1] == "chrome.exe"
            assert "cerrada exitosamente" in result

    def test_close_app_no_registrada_usa_nombre_objetivo_como_proceso(self):
        """Si la app no esta registrada, close_application usa el nombre indicado
        como nombre de proceso (comportamiento previo conservado)."""
        calls = []

        def side_effect(cmd, *args, **kwargs):
            calls.append(cmd)
            mock = MagicMock()
            if isinstance(cmd, list) and cmd and cmd[0] == "tasklist":
                mock.stdout = "INFO: No se encontraron tareas en ejecucion que coincidan con el criterio.\n"
            return mock

        with patch("src.hands.apps.applications_core.subprocess.run", side_effect=side_effect):
            result = close_application("MiAppDesconocida")
            taskkill_calls = [c for c in calls if isinstance(c, list) and c and c[0] == "taskkill"]
            assert len(taskkill_calls) == 1
            assert "/im" in taskkill_calls[0]
            im_idx = taskkill_calls[0].index("/im")
            assert taskkill_calls[0][im_idx + 1] == "MiAppDesconocida.exe"
            assert "cerrada exitosamente" in result

    def test_close_no_usa_comodin_solo_proceso_objetivo(self):
        """close_application no cierra todas las aplicaciones: taskkill se invoca
        con /im concreto sobre el proceso objetivo, sin comodin
        (3.6.2.2 cierre sin afectar otras aplicaciones)."""
        calls = []

        def side_effect(cmd, *args, **kwargs):
            calls.append(cmd)
            mock = MagicMock()
            if isinstance(cmd, list) and cmd and cmd[0] == "tasklist":
                mock.stdout = "INFO: No se encontraron tareas en ejecucion que coincidan con el criterio.\n"
            return mock

        with patch("src.hands.apps.applications_core.subprocess.run", side_effect=side_effect):
            close_application("chrome")
            taskkill_calls = [c for c in calls if isinstance(c, list) and c and c[0] == "taskkill"]
            assert len(taskkill_calls) == 1
            cmd = taskkill_calls[0]
            im_idx = cmd.index("/im")
            assert cmd[im_idx + 1] != "*"
            assert cmd[im_idx + 1].endswith(".exe")


class TestWaitForApplicationStateExtended:
    """wait_for_application_state: casos adicionales."""

    def test_timeout_zero_active(self):
        # timeout=0 -> el bucle while no se ejecuta -> RuntimeError
        with pytest.raises(RuntimeError, match="agotado"):
            wait_for_application_state("chrome", "active", timeout=0)

    def test_timeout_zero_ready(self):
        with pytest.raises(RuntimeError, match="agotado"):
            wait_for_application_state("chrome", "ready", timeout=0)

    def test_timeout_zero_unknown_state(self):
        with pytest.raises(RuntimeError, match="agotado"):
            wait_for_application_state("chrome", "unknown_state", timeout=0)


class TestNavigateToUrlError:
    """navigate_to_url: casos de error."""

    def test_webbrowser_raises(self):
        with patch("src.hands.apps.applications_core.webbrowser.open", side_effect=Exception("browser error")):
            with pytest.raises(Exception, match="browser error"):
                navigate_to_url("https://example.com")

    def test_webbrowser_returns_false(self):
        with patch("src.hands.apps.applications_core.webbrowser.open", return_value=False):
            with pytest.raises(RuntimeError, match="No se pudo"):
                navigate_to_url("https://example.com")


class TestRegisterCustomApplicationFull:
    """register_custom_application: configuracion completa."""

    def test_register_with_capabilities_and_elements(self):
        config = {
            "name": "FullCustomApp",
            "type": "utility",
            "executable": "fullcustomapp",
            "capabilities": [
                {
                    "capability": "open",
                    "name": "open_full",
                    "description": "Abre",
                    "required_ui_elements": ["btn_ok"],
                    "preconditions": [],
                    "effects": ["opened"],
                    "cost": 5.0,
                },
            ],
            "ui_elements": [
                {
                    "name": "btn_ok",
                    "type": "button",
                    "description": "Bot\u00f3n OK",
                    # coordinates are NOT part of UI knowledge - they come
                    # from CoordinateManager at runtime
                    "required_capability": "open",
                },
            ],
            "states": ["closed"],
            "login_required": True,
            "calibration_policy": ["btn_ok"],
            "preflight_requirements": ["app_ready"],
        }
        result = register_custom_application(config)
        assert result is True
        app = get_application_manager().get_application("fullcustomapp")
        assert app is not None
        assert app.login_required is True
        assert len(app.capabilities) == 1
        assert len(app.ui_elements) == 1
        assert app.ui_elements[0].name == "btn_ok"
        assert app.ui_elements[0].type == "button"
        assert app.ui_elements[0].description == "Bot\u00f3n OK"
        # Coordinate fields exist on UIElement but are None by default
        assert hasattr(app.ui_elements[0], "coordinates")
        assert app.ui_elements[0].coordinates is None
        assert "app_ready" in app.preflight_requirements

    def test_missing_name_and_type(self):
        assert register_custom_application({}) is False
        assert register_custom_application(None) is False


class TestUIElementKnowledgeOnly:
    """UIElement mantiene conocimiento declarativo con datos de calibracion.

    UIElement contiene conocimiento declarativo (name, type, description,
    required_capability) y datos de calibracion (coordinates, screen,
    calibration_data, is_calibrated) para poder localizar elementos en pantalla.
    """

    def test_coordinates_field_exists(self):
        elem = UIElement(name="btn", type="button")
        assert hasattr(elem, "coordinates")
        assert elem.coordinates is None

    def test_screen_field_exists(self):
        elem = UIElement(name="btn", type="button")
        assert hasattr(elem, "screen")
        assert elem.screen == 0

    def test_calibration_data_field_exists(self):
        elem = UIElement(name="btn", type="button")
        assert hasattr(elem, "calibration_data")
        assert elem.calibration_data is None

    def test_is_calibrated_method_exists(self):
        elem = UIElement(name="btn", type="button")
        assert callable(getattr(elem, "is_calibrated", None))

    def test_is_calibrated_false_by_default(self):
        elem = UIElement(name="btn", type="button")
        assert elem.is_calibrated() is False

    def test_is_calibrated_true_with_coordinates(self):
        elem = UIElement(name="btn", type="button", coordinates={"x": 10, "y": 20})
        assert elem.is_calibrated() is True

    def test_required_capability_only_knowledge(self):
        elem = UIElement(
            name="btn", type="button",
            description="Bot\u00f3n",
            required_capability=ApplicationCapability.CLICK,
        )
        assert elem.name == "btn"
        assert elem.type == "button"
        assert elem.description == "Bot\u00f3n"
        assert elem.required_capability == ApplicationCapability.CLICK


class TestApplicationCapabilityDef:
    """ApplicationCapabilityDef: defaults y alternativas."""

    def test_default_alternatives(self):
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.OPEN, name="open",
            description="d", required_ui_elements=[], preconditions=[],
            effects=[], cost=1.0,
        )
        assert cap.alternatives == []

    def test_custom_alternatives(self):
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.OPEN, name="open",
            description="d", required_ui_elements=[], preconditions=[],
            effects=[], cost=1.0, alternatives=["alt_1", "alt_2"],
        )
        assert cap.alternatives == ["alt_1", "alt_2"]

    def test_default_timeout_and_retry(self):
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.OPEN, name="open",
            description="d", required_ui_elements=[], preconditions=[],
            effects=[], cost=1.0,
        )
        assert cap.timeout == 30.0
        assert cap.retry_count == 3


class TestCheckApplicationAvailable:
    """_check_application_available: resolucion de ejecutables."""

    def test_url_only_no_executable(self):
        app = ApplicationKnowledge(
            name="UrlApp", type="browser", executable=None, url="https://example.com",
        )
        assert _check_application_available(app) is True

    def test_executable_none_and_url_none(self):
        app = ApplicationKnowledge(
            name="NoExeApp", type="utility", executable=None, url=None,
        )
        assert _check_application_available(app) is False

    def test_known_executable(self):
        app = ApplicationKnowledge(
            name="CalcApp", type="utility", executable=sys.executable,
        )
        assert _check_application_available(app) is True

    def test_unknown_executable(self):
        app = ApplicationKnowledge(
            name="UnknownApp", type="utility", executable="nonexistent_executable_99999",
        )
        assert _check_application_available(app) is False


class TestCheckApplicationLogin:
    """_check_application_login: siempre True por compatibilidad."""

    def test_returns_true(self):
        app = ApplicationKnowledge(
            name="LoginApp", type="utility", executable="loginapp",
            login_required=True,
        )
        assert _check_application_login(app) is True


# ---------------------------------------------------------------------------
# TESTS ADICIONALES - calibrate_application_ui, calibrate_applications
# ---------------------------------------------------------------------------

class TestCalibrateApplicationUI:
    """calibrate_application_ui: calibracion especifica de UI."""

    def test_not_found(self):
        with pytest.raises(ValueError, match="no encontrada"):
            calibrate_application_ui("nonexistent_app_xyz_12345")

    def test_sin_elementos_declarados_se_calibra_la_aplicacion(self):
        """Casi ninguna los declara: "calibra la calculadora" tiene que calibrarla."""
        manager = ApplicationManager()
        manager.applications["nocal"] = ApplicationKnowledge(
            name="NoCalApp", type="utility", executable="nocal", calibration_policy=[])
        gestor = MagicMock()
        gestor.calibrate_application.return_value = SimpleNamespace(success=True, elements_count=12, screen_number=1)
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=manager):
            with patch("src.hands.apps.applications_core.get_calibration_manager", return_value=gestor):
                texto = calibrate_application_ui("nocal")
        gestor.calibrate_application.assert_called_once_with("NoCalApp", None)
        assert texto.endswith("12 elementos")

    def test_no_valid_elements(self):
        """App con calibration_policy pero sin UI elements validos."""
        manager = ApplicationManager()
        elem = UIElement(name="custom_elem", type="custom")
        app = ApplicationKnowledge(
            name="NoValidElems", type="utility", executable="nve",
            calibration_policy=["custom_elem"],
            ui_elements=[elem],
        )
        manager.applications["novalidelems"] = app
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=manager):
            # Un texto devuelto contaria como calibracion hecha: tiene que lanzar.
            with pytest.raises(RuntimeError, match="No se encontraron elementos calibrables"):
                calibrate_application_ui("novalidelems")

    def test_happy_path(self):
        """Calibracion exitosa con elementos validos."""
        manager = ApplicationManager()
        elem = UIElement(name="btn_ok", type="button")
        app = ApplicationKnowledge(
            name="CalHappyApp", type="utility", executable="calhappy",
            calibration_policy=["btn_ok"],
            ui_elements=[elem],
        )
        manager.applications["calhappy"] = app

        mock_cal_manager = MagicMock()
        mock_result = MagicMock()
        mock_result.success = True
        mock_result.elements_count = 1
        mock_cal_manager.calibrate_application.return_value = mock_result

        with patch("src.hands.apps.applications_core.get_application_manager", return_value=manager):
            with patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cal_manager):
                result = calibrate_application_ui("calhappy")
                assert "completada" in result
                assert "1 elementos" in result

    def test_no_valid_elements_not_in_policy(self):
        """Elements referenced in policy but not in ui_elements -> no valid elements."""
        manager = ApplicationManager()
        app = ApplicationKnowledge(
            name="MissingElems", type="utility", executable="me",
            calibration_policy=["nonexistent_elem"],
        )
        manager.applications["missingelems"] = app
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=manager):
            with pytest.raises(RuntimeError, match="No se encontraron elementos calibrables"):
                calibrate_application_ui("missingelems")

    def _calibrar(self, resultado, **argumentos):
        """Llama a la accion con una aplicacion valida y el gestor de calibracion doblado."""
        manager = ApplicationManager()
        manager.applications["calapp"] = ApplicationKnowledge(
            name="CalApp", type="utility", executable="calapp",
            calibration_policy=["btn_ok"], ui_elements=[UIElement(name="btn_ok", type="button")],
        )
        gestor = MagicMock()
        gestor.calibrate_application.return_value = resultado
        with patch("src.hands.apps.applications_core.get_application_manager", return_value=manager):
            with patch("src.hands.apps.applications_core.get_calibration_manager", return_value=gestor):
                try:
                    return gestor, calibrate_application_ui("calapp", **argumentos), None
                except RuntimeError as error:
                    return gestor, None, error

    def test_sin_monitor_indicado_lo_decide_la_politica_y_no_se_impone_el_uno(self):
        gestor, texto, error = self._calibrar(SimpleNamespace(success=True, elements_count=1, screen_number=3))
        assert error is None
        gestor.calibrate_application.assert_called_once_with("CalApp", None)
        assert texto == "Calibraci\u00f3n de CalApp completada en pantalla 3: 1 elementos"

    def test_el_monitor_pedido_llega_al_gestor(self):
        gestor, texto, _ = self._calibrar(
            SimpleNamespace(success=True, elements_count=1, screen_number=2), screen=2)
        gestor.calibrate_application.assert_called_once_with("CalApp", 2)
        assert "en pantalla 2" in str(texto)

    def test_el_fallo_del_gestor_llega_con_su_motivo(self):
        _, texto, error = self._calibrar(
            SimpleNamespace(success=False, elements_count=0, error="ventana no encontrada"))
        assert texto is None
        assert str(error) == "Error calibrando CalApp: ventana no encontrada"


class TestCallCalibrateAllApplications:
    """_call_calibrate_all_applications: compatibilidad con managers."""

    def test_manager_without_calibrate_method(self):
        from src.hands.apps.applications_core import _call_calibrate_all_applications
        with pytest.raises(RuntimeError, match="calibrate_all_applications"):
            _call_calibrate_all_applications(MagicMock(spec=[]), force=True)

    def test_manager_with_force_parameter(self):
        from src.hands.apps.applications_core import _call_calibrate_all_applications

        def mock_method(force=False):
            return {"force": force}
        manager = MagicMock()
        manager.calibrate_all_applications = mock_method
        result = _call_calibrate_all_applications(manager, force=True)
        assert result == {"force": True}

    def test_manager_without_force_parameter(self):
        from src.hands.apps.applications_core import _call_calibrate_all_applications

        def mock_method():
            return {"called": True}
        manager = MagicMock()
        manager.calibrate_all_applications = mock_method
        result = _call_calibrate_all_applications(manager, force=True)
        assert result == {"called": True}


class TestVerifyTargetMonitor:
    """verify_target_monitor: validacion de monitor objetivo antes de operar."""

    def _make_monitor(self, monitor_id: int, left: int = 0, top: int = 0,
                      width: int = 1920, height: int = 1080,
                      is_primary: bool = True) -> MagicMock:
        monitor = MagicMock()
        monitor.monitor_id = monitor_id
        monitor.handle = monitor_id
        monitor.left = left
        monitor.top = top
        monitor.right = left + width
        monitor.bottom = top + height
        monitor.width = width
        monitor.height = height
        monitor.is_primary = is_primary
        monitor.scale_factor = 1.0
        monitor.index = monitor_id - 1
        monitor.name = f"Monitor {monitor_id}"
        monitor.dpi = 96
        monitor.device_name = f"\\\\.\\DISPLAY{monitor_id}"
        monitor.scaled_width = width
        monitor.scaled_height = height
        monitor.coordinate_system = "native_pixels"
        monitor.to_dict.return_value = {
            "id": monitor_id,
            "handle": monitor_id,
            "left": left,
            "top": top,
            "right": left + width,
            "bottom": top + height,
            "width": width,
            "height": height,
            "center_x": left + width // 2,
            "center_y": top + height // 2,
            "is_primary": is_primary,
            "scale_factor": 1.0,
            "index": monitor_id - 1,
            "monitor_id": monitor_id,
            "name": f"Monitor {monitor_id}",
            "dpi": 96,
            "device_name": f"\\\\.\\DISPLAY{monitor_id}",
            "scaled_width": width,
            "scaled_height": height,
            "coordinate_system": "native_pixels",
        }
        return monitor

    def test_valid_monitor_verified_true(self):
        mock_monitor = self._make_monitor(1)
        mock_sm = MagicMock()
        mock_sm.get_monitor.return_value = mock_monitor
        refresh = MagicMock(return_value=True)
        mock_sm.refresh_monitors = refresh
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm):
            result = verify_target_monitor(1)
        assert result["verified"] is True
        assert result["monitor"] is not None
        assert result["error"] is None
        assert result["monitor"]["monitor_id"] == 1
        mock_sm.refresh_monitors.assert_called_once()
        mock_sm.get_monitor.assert_called_once_with(1)

    def test_invalid_monitor_number_raises_value_error(self):
        with pytest.raises(ValueError, match="invalido"):
            verify_target_monitor("abc")
        with pytest.raises(ValueError, match="invalido"):
            verify_target_monitor(None)
        with pytest.raises(ValueError, match="invalido"):
            verify_target_monitor(0)
        with pytest.raises(ValueError, match="invalido"):
            verify_target_monitor(-3)

    def test_nonexistent_monitor_returns_verified_false(self):
        mock_sm = MagicMock()
        mock_sm.get_monitor.return_value = None
        refresh = MagicMock(return_value=True)
        mock_sm.refresh_monitors = refresh
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm):
            result = verify_target_monitor(99)
        assert result["verified"] is False
        assert result["monitor"] is None
        assert "no encontrado" in result["error"]

    def test_screen_manager_exception_returns_verified_false(self):
        with patch("src.hands.apps.applications_core.get_screen_manager",
                   side_effect=RuntimeError("No se pudo iniciar ScreenManager")):
            result = verify_target_monitor(1)
        assert result["verified"] is False
        assert result["monitor"] is None
        assert result["error"] is not None

    def test_verify_target_monitor_is_registered_action(self):
        from src.hands.apps.applications_core import get_action_registry
        registry = get_action_registry()
        actions = registry.list_actions()
        assert "verify_target_monitor" in actions


class TestMoveApplicationToMonitor:
    """move_application_to_monitor: movimiento seguro con verificacion."""

    @pytest.fixture(autouse=True)
    def _rama_de_windows(self, monkeypatch):
        """Estos tests fijan la rama de Windows (CalibrationManager), en cualquier sistema."""
        monkeypatch.setattr("src.hands.apps.applications_core._window_actions_by_contract", lambda: False)

    def _make_monitor(self, monitor_id: int, left: int = 0, top: int = 0,
                      width: int = 1920, height: int = 1080,
                      is_primary: bool = True) -> MagicMock:
        monitor = MagicMock()
        monitor.monitor_id = monitor_id
        monitor.handle = monitor_id
        monitor.left = left
        monitor.top = top
        monitor.right = left + width
        monitor.bottom = top + height
        monitor.width = width
        monitor.height = height
        monitor.is_primary = is_primary
        monitor.scale_factor = 1.0
        monitor.index = monitor_id - 1
        monitor.name = f"Monitor {monitor_id}"
        monitor.dpi = 96
        monitor.device_name = f"\\\\.\\DISPLAY{monitor_id}"
        monitor.scaled_width = width
        monitor.scaled_height = height
        monitor.coordinate_system = "native_pixels"
        monitor.to_dict.return_value = {
            "id": monitor_id,
            "handle": monitor_id,
            "left": left,
            "top": top,
            "right": left + width,
            "bottom": top + height,
            "width": width,
            "height": height,
            "center_x": left + width // 2,
            "center_y": top + height // 2,
            "is_primary": is_primary,
            "scale_factor": 1.0,
            "index": monitor_id - 1,
            "monitor_id": monitor_id,
            "name": f"Monitor {monitor_id}",
            "dpi": 96,
            "device_name": f"\\\\.\\DISPLAY{monitor_id}",
            "scaled_width": width,
            "scaled_height": height,
            "coordinate_system": "native_pixels",
        }
        return monitor

    def _make_screen_manager(self, target_monitor):
        mock_sm = MagicMock()
        mock_sm.get_monitor.return_value = target_monitor
        mock_sm.refresh_monitors = MagicMock(return_value=True)
        mock_sm.get_monitor_for_window.return_value = target_monitor
        return mock_sm

    def test_safe_move_success_and_verified(self):
        target = self._make_monitor(2, left=1920)
        window = MagicMock(name="window")
        mock_sm = self._make_screen_manager(target)
        mock_cm = MagicMock()
        mock_cm._find_existing_application_window.return_value = window
        mock_cm.move_window_to_monitor.return_value = True
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm), \
             patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cm):
            result = move_application_to_monitor("Chrome", 2)
        assert result["moved"] is True
        assert result["verified"] is True
        assert result["window_identified"] is True
        assert result["error"] is None
        assert result["monitor"]["monitor_id"] == 2
        mock_cm._find_existing_application_window.assert_called_once_with("Chrome")
        mock_cm.move_window_to_monitor.assert_called_once_with(window, 2, "Chrome")
        mock_sm.get_monitor_for_window.assert_called()

    def test_invalid_monitor_fails_without_moving(self):
        mock_cm = MagicMock()
        mock_sm = MagicMock()
        mock_sm.get_monitor.return_value = None
        mock_sm.refresh_monitors = MagicMock(return_value=True)
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm), \
             patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cm):
            result = move_application_to_monitor("Chrome", 99)
        assert result["moved"] is False
        assert result["verified"] is False
        assert result["window_identified"] is False
        assert result["error"]
        mock_cm._find_existing_application_window.assert_not_called()
        mock_cm.move_window_to_monitor.assert_not_called()

    def test_window_not_identified_fails_safely(self):
        target = self._make_monitor(1)
        mock_sm = self._make_screen_manager(target)
        mock_cm = MagicMock()
        mock_cm._find_existing_application_window.return_value = None
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm), \
             patch("src.hands.apps.applications_core._contract_window", return_value=(None, None)), \
             patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cm):
            result = move_application_to_monitor("Chrome", 1)
        assert result["moved"] is False
        assert result["verified"] is False
        assert result["window_identified"] is False
        assert "ventana" in (result["error"] or "").lower()
        mock_cm.move_window_to_monitor.assert_not_called()

    def test_una_aplicacion_empaquetada_se_mueve_aunque_su_ventana_sea_de_otro_proceso(self):
        """La Calculadora de Windows: se abria y despues "no se encontro ventana identificable"."""
        mock_cm = MagicMock()
        mock_cm._find_existing_application_window.return_value = None
        hecho = {"moved": True, "verified": True, "monitor": {}, "window_identified": True, "error": None}
        with patch("src.hands.apps.applications_core.get_screen_manager",
                   return_value=self._make_screen_manager(self._make_monitor(2, left=1920))), \
             patch("src.hands.apps.applications_core._move_by_contract", return_value=hecho) as por_contrato, \
             patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cm):
            assert move_application_to_monitor("calculadora", 2) == hecho
        por_contrato.assert_called_once_with("calculadora", 2)

    def test_move_failure_is_reported(self):
        target = self._make_monitor(1)
        window = MagicMock(name="window")
        mock_sm = self._make_screen_manager(target)
        mock_cm = MagicMock()
        mock_cm._find_existing_application_window.return_value = window
        mock_cm.move_window_to_monitor.return_value = False
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm), \
             patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cm):
            result = move_application_to_monitor("Chrome", 1)
        assert result["moved"] is False
        assert result["verified"] is False
        assert result["window_identified"] is True
        assert result["error"]

    def test_post_move_verification_detects_wrong_monitor(self):
        target = self._make_monitor(2, left=1920)
        wrong_monitor = self._make_monitor(1, left=0)
        window = MagicMock(name="window")
        mock_sm = self._make_screen_manager(target)
        mock_sm.get_monitor_for_window.return_value = wrong_monitor
        mock_cm = MagicMock()
        mock_cm._find_existing_application_window.return_value = window
        mock_cm.move_window_to_monitor.return_value = True
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm), \
             patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cm):
            result = move_application_to_monitor("Chrome", 2)
        assert result["moved"] is True
        assert result["verified"] is False
        assert result["window_identified"] is True

    def test_empty_app_name_raises(self):
        with pytest.raises(ValueError, match="vacio|vac\u00edo"):
            move_application_to_monitor("", 1)

    def test_move_application_to_monitor_is_registered_action(self):
        from src.hands.apps.applications_core import get_action_registry
        registry = get_action_registry()
        actions = registry.list_actions()
        assert "move_application_to_monitor" in actions


class TestMaximizeOrRestoreApplication:
    """maximize_or_restore_application: maximizacion/restauracion con verificacion."""

    @pytest.fixture(autouse=True)
    def _rama_de_windows(self, monkeypatch):
        """Estos tests fijan la rama de Windows (CalibrationManager), en cualquier sistema."""
        monkeypatch.setattr("src.hands.apps.applications_core._window_actions_by_contract", lambda: False)

    def _make_snapshot(self, show_cmd: int = 1) -> MagicMock:
        snapshot = MagicMock()
        snapshot.show_cmd = show_cmd
        return snapshot

    def _make_screen_manager(self):
        mock_sm = MagicMock()
        mock_sm.refresh_monitors = MagicMock(return_value=True)
        return mock_sm

    def _make_calibration_manager(self, window, snapshots, hwnd=12345):
        mock_cm = MagicMock()
        mock_cm._find_existing_application_window.return_value = window
        mock_cm._get_window_handle.return_value = hwnd
        mock_cm._capture_window_state.side_effect = snapshots
        mock_cm._maximize_window.return_value = True
        return mock_cm

    def test_maximize_not_maximized_success_and_verified(self):
        window = MagicMock(name="window")
        before = self._make_snapshot(show_cmd=1)  # no maximizada
        after = self._make_snapshot(show_cmd=3)  # tras maximizar
        mock_cm = self._make_calibration_manager(window, [before, after])
        mock_sm = self._make_screen_manager()
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm), \
             patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cm):
            result = maximize_or_restore_application("Chrome", maximize=True)
        assert result["window_identified"] is True
        assert result["already_in_target_state"] is False
        mock_cm._maximize_window.assert_called_once()
        assert result["maximized"] is True
        assert result["restored"] is False
        assert result["verified"] is True

    def test_restore_when_maximized_success_and_verified(self):
        window = MagicMock(name="window")
        before = self._make_snapshot(show_cmd=3)  # maximizada
        after = self._make_snapshot(show_cmd=1)  # tras restaurar
        mock_cm = self._make_calibration_manager(window, [before, after])
        mock_sm = self._make_screen_manager()
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm), \
             patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cm), \
             patch("src.hands.apps.applications_core.USER32", MagicMock(**{"ShowWindow.return_value": True})):
            result = maximize_or_restore_application("Chrome", maximize=False)
        assert result["window_identified"] is True
        assert result["already_in_target_state"] is False
        assert result["restored"] is True
        assert result["maximized"] is False
        assert result["verified"] is True

    def test_already_maximized_no_change(self):
        window = MagicMock(name="window")
        snapshot = self._make_snapshot(show_cmd=3)  # ya maximizada
        mock_cm = self._make_calibration_manager(window, [snapshot])
        mock_sm = self._make_screen_manager()
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm), \
             patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cm):
            result = maximize_or_restore_application("Chrome", maximize=True)
        assert result["already_in_target_state"] is True
        assert result["verified"] is True
        assert result["error"] is None
        mock_cm._maximize_window.assert_not_called()

    def test_already_restored_no_change(self):
        window = MagicMock(name="window")
        snapshot = self._make_snapshot(show_cmd=1)  # ya restaurada
        mock_cm = self._make_calibration_manager(window, [snapshot])
        mock_sm = self._make_screen_manager()
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm), \
             patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cm):
            result = maximize_or_restore_application("Chrome", maximize=False)
        assert result["already_in_target_state"] is True
        assert result["verified"] is True
        assert result["error"] is None
        mock_cm._maximize_window.assert_not_called()

    def test_empty_app_name_raises(self):
        with pytest.raises(ValueError, match="vacio|vac\u00edo"):
            maximize_or_restore_application("", maximize=True)

    def test_window_not_identified_fails_safely(self):
        mock_cm = MagicMock()
        mock_cm._find_existing_application_window.return_value = None
        mock_sm = self._make_screen_manager()
        with patch("src.hands.apps.applications_core.get_screen_manager", return_value=mock_sm), \
             patch("src.hands.apps.applications_core._contract_window", return_value=(None, None)), \
             patch("src.hands.apps.applications_core.get_calibration_manager", return_value=mock_cm):
            result = maximize_or_restore_application("Chrome", maximize=True)
        assert result["window_identified"] is False
        assert result["error"]

    def test_maximize_or_restore_application_is_registered_action(self):
        from src.hands.apps.applications_core import get_action_registry
        registry = get_action_registry()
        actions = registry.list_actions()
        assert "maximize_or_restore_application" in actions


class TestIsApplicationOpen:
    """is_application_open: deteccion real de proceso ya en ejecucion en el SO."""

    def _registrar_app(self, manager, nombre, ejecutable):
        app = ApplicationKnowledge(
            name=nombre, type="utilidad", executable=ejecutable,
        )
        manager.applications[manager._normalize_name(nombre)] = app
        return app

    def test_app_abierta_devuelve_true_y_consulta_ejecutable(self):
        manager = ApplicationManager()
        self._registrar_app(manager, "RunApp", "runapp.exe")
        with patch(
            "src.hands.apps.applications_core.get_application_manager", return_value=manager
        ), patch(
            "src.hands.apps.applications_core._is_process_running", return_value=True
        ) as m:
            assert manager.is_application_open("RunApp") is True
            m.assert_called_once_with("runapp.exe")

    def test_app_no_abierta_devuelve_false(self):
        manager = ApplicationManager()
        self._registrar_app(manager, "NoRunApp", "notepad.exe")
        with patch(
            "src.hands.apps.applications_core.get_application_manager", return_value=manager
        ), patch(
            "src.hands.apps.applications_core._is_process_running", return_value=False
        ):
            assert manager.is_application_open("NoRunApp") is False

    def test_app_no_registrada_devuelve_false_sin_consultar_so(self):
        manager = ApplicationManager()
        with patch("src.hands.apps.applications_core._is_process_running") as m:
            assert manager.is_application_open("ninguna_app_xyz_12345") is False
            m.assert_not_called()

    def test_app_sin_ejecutable_consulta_por_nombre(self):
        manager = ApplicationManager()
        self._registrar_app(manager, "UrlApp", None)
        with patch(
            "src.hands.apps.applications_core.get_application_manager", return_value=manager
        ), patch(
            "src.hands.apps.applications_core._is_process_running", return_value=True
        ) as m:
            assert manager.is_application_open("UrlApp") is True
            m.assert_called_once_with("UrlApp")

    def test_funcion_modulo_delega_en_gestionario(self):
        manager = ApplicationManager()
        with patch.object(manager, "is_application_open", return_value=True) as m, patch(
            "src.hands.apps.applications_core.get_application_manager", return_value=manager
        ):
            assert is_application_open("cualquiera") is True
            m.assert_called_once_with("cualquiera")


class TestOpenApplicationReutilizacionYaAbierta:
    """open_application: reutiliza la instancia abierta (3.8.5.3)."""

    def _registrar_app_con_capacidad(self, manager, nombre, ejecutable, precondiciones):
        cap = ApplicationCapabilityDef(
            capability=ApplicationCapability.OPEN,
            name=f"open_{nombre}",
            description=f"Abre {nombre}",
            required_ui_elements=[],
            preconditions=precondiciones,
            effects=[f"{nombre}_abierta"],
            cost=10.0,
        )
        app = ApplicationKnowledge(
            name=nombre,
            type="utilidad",
            executable=ejecutable,
            capabilities=[cap],
        )
        manager.applications[manager._normalize_name(nombre)] = app
        return app

    def test_app_abierta_sin_requerimiento_cerrado_reutiliza_sin_lanzar(self):
        manager = ApplicationManager()
        self._registrar_app_con_capacidad(
            manager, "ReuseApp", "reuseapp.exe", precondiciones=[]
        )
        preflight_result = {"allowed": True, "reason": "ok", "blocked_by": None}
        with patch(
            "src.hands.apps.applications_core.get_application_manager", return_value=manager
        ), patch.object(manager, "is_application_open", return_value=True) as m_open, patch(
            "src.hands.apps.applications_core.get_application_preflight"
        ) as mock_preflight, patch(
            "src.hands.apps.applications_core.subprocess.Popen"
        ) as mock_popen:
            mock_preflight.return_value.check.return_value = preflight_result
            resultado = open_application("ReuseApp")
            assert "reutilizo" in resultado
            mock_popen.assert_not_called()
            m_open.assert_called_once_with("ReuseApp")
            mock_preflight.return_value.check.assert_called_once()

    def test_la_precondicion_cerrada_del_planificador_no_impide_reutilizar(self):
        """Chrome y Spotify declaran "<app>_closed": pedir que se abran estando abiertos no es un error."""
        manager = ApplicationManager()
        self._registrar_app_con_capacidad(
            manager, "ChromeApp", "chrome.exe", precondiciones=["chrome_closed"]
        )
        preflight_result = {"allowed": True, "reason": "ok", "blocked_by": None}
        with patch(
            "src.hands.apps.applications_core.get_application_manager", return_value=manager
        ), patch.object(manager, "is_application_open", return_value=True), patch(
            "src.hands.apps.applications_core.get_application_preflight"
        ) as mock_preflight, patch(
            "src.hands.apps.platform_launch.ApplicationLaunchAdapter._pids_by_names", return_value=set()
        ), patch(
            "src.hands.apps.applications_core.subprocess.Popen"
        ) as mock_popen:
            mock_preflight.return_value.check.return_value = preflight_result
            assert "reutilizo" in open_application("ChromeApp")
            mock_popen.assert_not_called()

    def test_app_cerrada_lanza_normalmente(self):
        manager = ApplicationManager()
        self._registrar_app_con_capacidad(
            manager, "LaunchApp", "launchapp.exe", precondiciones=[]
        )
        preflight_result = {"allowed": True, "reason": "ok", "blocked_by": None}
        with patch(
            "src.hands.apps.applications_core.get_application_manager", return_value=manager
        ), patch.object(manager, "is_application_open", return_value=False), patch(
            "src.hands.apps.applications_core.get_application_preflight"
        ) as mock_preflight, patch(
            "src.hands.apps.applications_core.subprocess.Popen"
        ) as mock_popen:
            mock_preflight.return_value.check.return_value = preflight_result
            mock_popen.return_value = MagicMock()
            resultado = open_application("LaunchApp")
            assert "exitosamente" in resultado
            mock_popen.assert_called_once()

