# -*- coding: ascii -*-
"""
Tests de ``PlanningCapabilityService`` (src/hands/planner/planning_capabilities.py)
y de su uso desde ``ApplicationKnowledgeIntegrator``.

Comprueban que al Planner solo llegan capacidades sustentadas a la vez por:
una capacidad DECLARADA en el catalogo, una accion REAL registrada y habilitada
para el planificador, las capacidades del SO actual en estado DISPONIBLE y, si
actuan sobre la interfaz, recursos calibrados vigentes para la ventana actual.
Y que, si falta algo, se informa que falta con un codigo estable:

- capacidad declarada pero sin accion registrada (o deshabilitada para el
  Planner, o sin funcion): ``action_missing``;
- capacidad del SO sin permiso: ``permission_missing`` con instrucciones;
- capacidad del SO no soportada o no verificada: ``os_capability_unavailable``;
- elemento de interfaz sin calibracion vigente (sin ventana, sin recursos o sin
  el elemento requerido): ``element_not_calibrable``;
- capacidad no declarada (guardar, borrar, rellenar formularios, enviar...) o
  aplicacion fuera del catalogo: ``not_inferable`` (nunca se infiere por estar
  instalada).

Se sustituyen el ActionRegistry, los adaptadores del SO, el servicio de
vigencia de calibracion y el catalogo por dobles con datos conocidos; la logica
de decision es la de produccion. Multiplataforma, sin tocar data/.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from src.desktop.platform_contract import Capability, CapabilityReport, CapabilityStatus
from src.hands.planner.application_integration import ApplicationKnowledgeIntegrator
from src.hands.planner.planning_capabilities import (
    REASON_ACTION_MISSING,
    REASON_ELEMENT_NOT_CALIBRABLE,
    REASON_NOT_INFERABLE,
    REASON_OS_CAPABILITY_UNAVAILABLE,
    REASON_PERMISSION_MISSING,
    PlanningCapabilityService,
)

D = CapabilityStatus.DISPONIBLE


def _funcion(**_kwargs: Any) -> Any:
    return None


def _accion(name: str, capability: str, application: Optional[str] = None,
            effects: Optional[List[str]] = None, planner_enabled: bool = True, function: Any = _funcion) -> Any:
    return SimpleNamespace(
        name=name, capability=capability, application=application, effects=effects or [],
        planner_enabled=planner_enabled, function=function,
    )


class _Registro:
    def __init__(self, *acciones: Any) -> None:
        self.acciones = {a.name: a for a in acciones}

    def get_all_actions(self) -> Dict[str, Any]:
        return dict(self.acciones)


class _Capacidades:
    """Adaptador (escritorio o lanzamiento) con capacidades conocidas."""

    def __init__(self, estados: Dict[Capability, CapabilityStatus], instrucciones: str = "") -> None:
        self.estados = estados
        self.instrucciones = instrucciones

    def capabilities(self) -> Dict[Capability, CapabilityReport]:
        return {
            cap: CapabilityReport(cap, estado, "", self.instrucciones if estado == CapabilityStatus.SIN_PERMISO else "")
            for cap, estado in self.estados.items()
        }


class _Vigencia:
    def __init__(self, recursos: Optional[List[Dict[str, Any]]] = None) -> None:
        self.recursos = recursos or []
        self.llamadas: List[Any] = []

    def resources_for_planner(self, app_id: str, window_id: int) -> List[Dict[str, Any]]:
        self.llamadas.append((app_id, window_id))
        return list(self.recursos)


class _Catalogo:
    def __init__(self, *apps: Any) -> None:
        self.apps = {a.name.lower(): a for a in apps}

    def get_application(self, name: str) -> Any:
        return self.apps.get(str(name).lower())


def _cap(nombre: str, elementos: Optional[List[str]] = None) -> Any:
    return SimpleNamespace(capability=nombre, required_ui_elements=elementos or [])


def _app(nombre: str = "Bloc de notas", entity_id: str = "", capacidades: Optional[List[Any]] = None) -> Any:
    return SimpleNamespace(
        name=nombre,
        metadata={"entity_id": entity_id} if entity_id else {},
        capabilities=capacidades if capacidades is not None else [_cap("open")],
    )


ESCRITORIO_OK = {
    Capability.PROCESS_VERIFY: D, Capability.WINDOW_VERIFY: D, Capability.WINDOW_CONTROL: D,
    Capability.INPUT_CONTROL: D, Capability.SCREEN_CAPTURE: D, Capability.DISPLAY_ENUM: D,
}
LANZAMIENTO_OK = {
    Capability.DISCOVER: D, Capability.RESOLVE: D, Capability.PREFLIGHT: D,
    Capability.LAUNCH: D, Capability.PROCESS_VERIFY: D,
}


def _servicio(app: Any = None, acciones: Any = None, escritorio: Optional[Dict] = None,
              lanzamiento: Optional[Dict] = None, recursos: Optional[List[Dict[str, Any]]] = None,
              instrucciones: str = "") -> PlanningCapabilityService:
    return PlanningCapabilityService(
        registry=_Registro(*(acciones if acciones is not None else [
            _accion("open_application", "open_application", effects=["application_open"]),
            _accion("click_element", "click", effects=["element_clicked"]),
        ])),
        desktop=_Capacidades(escritorio if escritorio is not None else dict(ESCRITORIO_OK), instrucciones),
        launch_adapter=_Capacidades(lanzamiento if lanzamiento is not None else dict(LANZAMIENTO_OK)),
        validity=_Vigencia(recursos),
        app_manager=_Catalogo(app if app is not None else _app()),
    )


def _por_capacidad(exposiciones: Any) -> Dict[str, Any]:
    return {e.capability: e for e in exposiciones}


# ---------------------------------------------------------------------------
# Accion real + SO disponible
# ---------------------------------------------------------------------------


class TestCapacidadPlanificable:
    def test_open_con_accion_registrada_y_so_disponible_es_planificable(self):
        servicio = _servicio()
        expos = _por_capacidad(servicio.exposed_capabilities("Bloc de notas"))
        assert expos["open"].supported
        assert expos["open"].action_name == "open_application"
        assert expos["open"].expected_effects == ["application_open"]
        assert expos["open"].os_capability_status == {"launch": "DISPONIBLE", "process_verify": "DISPONIBLE"}
        assert [e.capability for e in servicio.plannable_capabilities("Bloc de notas")] == ["open"]
        assert servicio.explain_missing("Bloc de notas", "open") is None

    def test_accion_especifica_de_la_aplicacion_tiene_prioridad(self):
        app = _app(capacidades=[_cap("open")])
        servicio = _servicio(app, acciones=[
            _accion("open_application", "open_application"),
            _accion("abrir_bloc", "open", application="Bloc de notas"),
        ])
        assert _por_capacidad(servicio.exposed_capabilities("Bloc de notas"))["open"].action_name == "abrir_bloc"


class TestAccionInexistente:
    @pytest.mark.parametrize("acciones", [
        [],
        [_accion("open_application", "open_application", planner_enabled=False)],
        [_accion("open_application", "open_application", function=None)],
    ])
    def test_sin_accion_real_habilitada_es_action_missing(self, acciones):
        servicio = _servicio(acciones=acciones)
        expo = _por_capacidad(servicio.exposed_capabilities("Bloc de notas"))["open"]
        assert not expo.supported
        assert expo.reason_code == REASON_ACTION_MISSING
        assert servicio.plannable_capabilities("Bloc de notas") == []
        assert servicio.explain_missing("Bloc de notas", "open").reason_code == REASON_ACTION_MISSING


class TestCapacidadesDelSO:
    def test_sin_permiso_es_permission_missing_con_instrucciones(self):
        escritorio = dict(ESCRITORIO_OK)
        escritorio[Capability.INPUT_CONTROL] = CapabilityStatus.SIN_PERMISO
        app = _app(capacidades=[_cap("click", ["boton_guardar"])])
        servicio = _servicio(app, escritorio=escritorio, instrucciones="Conceder Accesibilidad",
                             recursos=[{"name": "boton_guardar"}])
        expo = _por_capacidad(servicio.exposed_capabilities("Bloc de notas", window_id=5))["click"]
        assert not expo.supported
        assert expo.reason_code == REASON_PERMISSION_MISSING
        falta = servicio.explain_missing("Bloc de notas", "click", window_id=5)
        assert falta.reason_code == REASON_PERMISSION_MISSING
        assert "Accesibilidad" in falta.instructions

    @pytest.mark.parametrize("estado", [CapabilityStatus.NO_SOPORTADO, CapabilityStatus.NO_VERIFICADO])
    def test_capacidad_del_so_no_disponible(self, estado):
        lanzamiento = dict(LANZAMIENTO_OK)
        lanzamiento[Capability.LAUNCH] = estado
        expo = _por_capacidad(_servicio(lanzamiento=lanzamiento).exposed_capabilities("Bloc de notas"))["open"]
        assert not expo.supported
        assert expo.reason_code == REASON_OS_CAPABILITY_UNAVAILABLE
        assert expo.os_capability_status["launch"] == estado.value


# ---------------------------------------------------------------------------
# Elementos de interfaz calibrados
# ---------------------------------------------------------------------------


class TestElementosCalibrados:
    def _app_click(self) -> Any:
        return _app(capacidades=[_cap("click", ["boton_guardar"])])

    def test_sin_ventana_actual_no_es_planificable(self):
        expo = _por_capacidad(_servicio(self._app_click()).exposed_capabilities("Bloc de notas"))["click"]
        assert not expo.supported
        assert expo.reason_code == REASON_ELEMENT_NOT_CALIBRABLE
        assert expo.requires_calibration

    def test_sin_recursos_vigentes_no_es_planificable(self):
        expo = _por_capacidad(_servicio(self._app_click(), recursos=[]).exposed_capabilities(
            "Bloc de notas", window_id=5))["click"]
        assert not expo.supported
        assert expo.reason_code == REASON_ELEMENT_NOT_CALIBRABLE

    def test_elemento_requerido_ausente_no_es_planificable(self):
        servicio = _servicio(self._app_click(), recursos=[{"name": "boton_abrir"}])
        expo = _por_capacidad(servicio.exposed_capabilities("Bloc de notas", window_id=5))["click"]
        assert not expo.supported
        assert expo.reason_code == REASON_ELEMENT_NOT_CALIBRABLE
        assert "boton_guardar" in expo.reason

    def test_con_el_elemento_calibrado_es_planificable(self):
        servicio = _servicio(self._app_click(), recursos=[{"name": "Boton Guardar", "control_id": "c1"}])
        expo = _por_capacidad(servicio.exposed_capabilities("Bloc de notas", window_id=5))["click"]
        assert expo.supported, expo.reason
        assert expo.action_name == "click_element"
        assert "boton_guardar" in expo.calibrated_resources

    def test_capacidad_de_interfaz_sin_elementos_declarados_exige_algun_recurso(self):
        app = _app(capacidades=[_cap("scroll")])
        servicio = _servicio(app, acciones=[_accion("scroll_window", "scroll")], recursos=[])
        expo = _por_capacidad(servicio.exposed_capabilities("Bloc de notas", window_id=5))["scroll"]
        assert not expo.supported
        assert expo.reason_code == REASON_ELEMENT_NOT_CALIBRABLE

    def test_recursos_se_piden_con_la_clave_de_calibracion_no_con_entity_id(self):
        app = _app(nombre="Google Chrome", entity_id="ent-123", capacidades=[_cap("click", ["omnibox"])])
        servicio = _servicio(app, recursos=[{"name": "omnibox"}])
        expo = _por_capacidad(servicio.exposed_capabilities("Google Chrome", window_id=9))["click"]
        assert expo.supported, expo.reason
        assert expo.app_id == "ent-123"
        assert servicio._get_validity().llamadas == [("chrome", 9)]


# ---------------------------------------------------------------------------
# Nada se infiere por estar instalada
# ---------------------------------------------------------------------------


class TestNoInferible:
    @pytest.mark.parametrize("capacidad", ["save", "delete", "fill_form", "send", "submit"])
    def test_capacidad_sensible_no_declarada_no_se_infiere(self, capacidad):
        servicio = _servicio(acciones=[
            _accion("open_application", "open_application"),
            _accion("accion_%s" % capacidad, capacidad),
        ])
        assert capacidad not in _por_capacidad(servicio.exposed_capabilities("Bloc de notas"))
        falta = servicio.explain_missing("Bloc de notas", capacidad)
        assert falta.reason_code == REASON_NOT_INFERABLE
        assert "sensible" in falta.detail

    def test_aplicacion_fuera_del_catalogo(self):
        servicio = _servicio()
        assert servicio.exposed_capabilities("Photoshop") == []
        assert servicio.plannable_capabilities("Photoshop") == []
        assert servicio.explain_missing("Photoshop", "open").reason_code == REASON_NOT_INFERABLE


# ---------------------------------------------------------------------------
# Integrador de conocimiento de aplicaciones
# ---------------------------------------------------------------------------


def _integrador() -> ApplicationKnowledgeIntegrator:
    # Sin __init__: no se carga el catalogo real ni la memoria.
    return ApplicationKnowledgeIntegrator.__new__(ApplicationKnowledgeIntegrator)


class TestIntegrador:
    def test_get_plannable_capabilities_devuelve_solo_las_planificables(self):
        app = _app(capacidades=[_cap("open"), _cap("click", ["boton_guardar"])])
        resultado = _integrador().get_plannable_capabilities("Bloc de notas", service=_servicio(app))
        assert [r["capability"] for r in resultado] == ["open"]

    def test_explain_missing_capability_devuelve_el_motivo(self):
        motivo = _integrador().explain_missing_capability("Bloc de notas", "delete", service=_servicio())
        assert motivo["reason_code"] == REASON_NOT_INFERABLE

    def test_filter_plannable_nodes_descarta_capacidades_no_planificables_y_anota_la_accion(self):
        app = _app(capacidades=[_cap("open"), _cap("click", ["boton_guardar"])])
        nodos = [
            SimpleNamespace(metadata={"source": "application_knowledge", "capability": "open", "application": "Bloc de notas"}),
            SimpleNamespace(metadata={"source": "application_knowledge", "capability": "click", "application": "Bloc de notas"}),
            SimpleNamespace(metadata={"source": "application_knowledge", "type": "application"}),
        ]
        filtrados = _integrador().filter_plannable_nodes(nodos, service=_servicio(app))
        assert len(filtrados) == 2
        assert filtrados[0].metadata["action"] == "open_application"
        assert filtrados[0].metadata["plannable"] is True
        assert "capability" not in filtrados[1].metadata


# ---------------------------------------------------------------------------
# El Planner solo planifica con capacidades que tienen accion real (3.8.7.1)
# ---------------------------------------------------------------------------


def _nodo(capacidad: str) -> Any:
    return SimpleNamespace(
        metadata={"source": "application_knowledge", "capability": capacidad, "application": "Bloc de notas"})


def _abrir_con_parametros() -> Any:
    accion = _accion("open_application", "open_application", effects=["application_open"])
    accion.parameters = {"app_name": {"type": "str", "required": True}}
    return accion


class TestNodosPlanificables:
    def _separar(self) -> Any:
        app = _app(capacidades=[_cap("open"), _cap("click", ["boton_guardar"]), _cap("navigate")])
        servicio = _servicio(app, acciones=[_abrir_con_parametros(), _accion("click_element", "click")])
        nodos = {
            "bloc_open": _nodo("open"), "bloc_click": _nodo("click"), "bloc_navigate": _nodo("navigate"),
            "app_bloc": SimpleNamespace(metadata={"source": "application_knowledge", "type": "application"}),
        }
        usables, faltan = _integrador().split_plannable_nodes(nodos, service=servicio)
        return nodos, usables, faltan

    def test_la_capacidad_sin_accion_registrada_se_queda_fuera_con_su_motivo(self):
        _, usables, faltan = self._separar()
        assert sorted(usables) == ["app_bloc", "bloc_click", "bloc_open"]
        assert [(f["node_id"], f["capability"], f["reason_code"]) for f in faltan] == [
            ("bloc_navigate", "navigate", REASON_ACTION_MISSING)]

    def test_la_capacidad_con_accion_sale_como_copia_con_la_accion_y_sus_parametros(self):
        nodos, usables, _ = self._separar()
        metadata = usables["bloc_open"].metadata
        assert metadata["plannable"] is True
        assert metadata["action"] == "open_application"
        assert metadata["action_parameters"] == {"app_name": "Bloc de notas"}
        assert "action" not in nodos["bloc_open"].metadata

    def test_lo_que_solo_depende_de_la_ventana_se_conserva_sin_tocar(self):
        nodos, usables, _ = self._separar()
        assert usables["bloc_click"] is nodos["bloc_click"]

    @pytest.mark.parametrize("estado, motivo", [
        (CapabilityStatus.SIN_PERMISO, REASON_PERMISSION_MISSING),
        (CapabilityStatus.NO_SOPORTADO, REASON_OS_CAPABILITY_UNAVAILABLE),
    ])
    def test_sin_permiso_o_sin_soporte_del_so_no_se_planifica(self, estado, motivo):
        servicio = _servicio(lanzamiento={**LANZAMIENTO_OK, Capability.LAUNCH: estado})
        usables, faltan = _integrador().split_plannable_nodes({"bloc_open": _nodo("open")}, service=servicio)
        assert usables == {}
        assert faltan[0]["reason_code"] == motivo


class TestPlannerUsaSoloLoPlanificable:
    def _planner(self, servicio: Any) -> Any:
        from src.hands.planner.planner import Planner

        integrador = _integrador()
        integrador._planning_service = lambda service=None: servicio
        planner = Planner.__new__(Planner)  # sin __init__: no carga el catalogo real
        planner.application_integrator = integrador
        planner.coordinate_manager = None
        planner.learning_system = None
        planner.available_nodes = {}
        return planner

    def _nodo_abrir(self) -> Any:
        from src.hands.planner.node import Node, NodeType

        return Node(
            id="bloc_open", type=NodeType.ACTION, name="Open", application="Bloc de notas",
            parameters={"application": "Bloc de notas", "capability": "open"},
            metadata={"source": "application_knowledge", "capability": "open", "application": "Bloc de notas"},
        )

    def test_el_paso_lleva_la_accion_registrada_y_los_parametros_que_acepta(self):
        from src.hands.planner.planner import Planner

        planner = self._planner(_servicio(acciones=[_abrir_con_parametros()]))
        nodo = self._nodo_abrir()
        usables, faltan = planner._nodes_for_planning({"bloc_open": nodo}, own_catalog=True)
        paso = planner._convert_node_to_execution_node(usables["bloc_open"])
        assert faltan == []
        assert paso["parameters"] == {"app_name": "Bloc de notas"}
        assert Planner._resolve_node_action_name(paso) == "open_application"
        assert nodo.parameters == {"application": "Bloc de notas", "capability": "open"}
        assert planner.available_nodes["bloc_open"] is nodo

    def test_los_nodos_que_da_quien_llama_no_se_filtran(self):
        planner = self._planner(_servicio(acciones=[]))
        nodo = self._nodo_abrir()
        usables, faltan = planner._nodes_for_planning({"bloc_open": nodo}, own_catalog=False)
        assert usables == {"bloc_open": nodo}
        assert faltan == []

    def test_sin_accion_registrada_la_capacidad_no_entra_en_el_plan_y_se_explica(self):
        planner = self._planner(_servicio(acciones=[]))
        usables, faltan = planner._nodes_for_planning({"bloc_open": self._nodo_abrir()}, own_catalog=True)
        assert usables == {}
        assert faltan[0]["reason_code"] == REASON_ACTION_MISSING
        assert planner.explain_missing_capability("Bloc de notas", "open")["reason_code"] == REASON_ACTION_MISSING
        assert planner.get_plannable_application_capabilities("Bloc de notas") == []

    def test_si_la_comprobacion_falla_no_se_quita_nada(self):
        planner = self._planner(None)
        planner.application_integrator = SimpleNamespace()  # sin split_plannable_nodes
        nodos = {"bloc_open": self._nodo_abrir()}
        assert planner._plannable_nodes(nodos) == (nodos, [])


# ---------------------------------------------------------------------------
# Aplicacion -> elementos observados -> accion -> resultado esperado (3.8.7.3)
# ---------------------------------------------------------------------------


MAPA = {
    "states": {
        "raiz": {"elements": [
            {"key": "k_ajustes", "name": "Ajustes", "control_type": "listitem", "exploration_allowed": True},
            {"key": "k_borrar", "name": "Borrar historial", "control_type": "button", "exploration_allowed": False},
            {"key": "k_campo", "name": "Mensaje", "control_type": "edit"},
        ]},
        "ajustes": {"elements": [
            {"key": "k_avisos", "name": "", "identifier": "tab_avisos", "control_type": "tabitem",
             "exploration_allowed": True},
        ]},
    },
    "transitions": [{"from_state": "raiz", "to_state": "ajustes", "evidence": {"element_key": "k_ajustes"}}],
}


class TestRelacionDeInterfaz:
    def _relacion(self, mapa: Any = None, recursos: Any = None, window_id: Any = None) -> Dict[str, Any]:
        pedidos: List[str] = []

        def cargar(clave: str) -> Any:
            pedidos.append(clave)
            return mapa

        servicio = _servicio(
            _app(capacidades=[_cap("open"), _cap("click")]), recursos=recursos,
            acciones=[_accion("activar_elemento_aplicacion", "activate_element", effects=["elemento_activado"])],
        )
        servicio._map_loader = cargar
        relacion = servicio.ui_relation("Bloc de notas", window_id)
        relacion["claves_pedidas"] = pedidos
        return relacion

    def test_une_los_elementos_del_mapa_con_la_accion_que_los_pulsa_y_a_donde_llevan(self):
        relacion = self._relacion(MAPA)
        assert relacion["action"] == "activar_elemento_aplicacion"
        assert relacion["expected_effects"] == ["elemento_activado"]
        assert relacion["map_states"] == 2
        assert relacion["claves_pedidas"] == ["notepad"]
        assert [(e["name"], e["state_id"], e["leads_to"]) for e in relacion["elements"]] == [
            ("Ajustes", "raiz", "ajustes"), ("tab_avisos", "ajustes", None)]

    def test_lo_que_la_politica_no_deja_pulsar_no_aparece(self):
        nombres = [e["name"] for e in self._relacion(MAPA)["elements"]]
        assert "Borrar historial" not in nombres
        assert "Mensaje" not in nombres

    def test_con_ventana_suma_los_recursos_calibrados_vigentes(self):
        relacion = self._relacion(MAPA, recursos=[{"name": "Guardar", "control_type": "button"}], window_id=5)
        assert relacion["elements"][0] == {
            "name": "Guardar", "control_type": "button", "source": "calibration", "state_id": None, "leads_to": None}
        assert len(relacion["elements"]) == 3

    def test_sin_mapa_ni_ventana_no_hay_elementos(self):
        relacion = self._relacion(None)
        assert relacion["elements"] == []
        assert relacion["map_states"] == 0

    def test_aplicacion_fuera_del_catalogo(self):
        servicio = PlanningCapabilityService(app_manager=_Catalogo(), registry=_Registro())
        assert servicio.ui_relation("Inventada")["elements"] == []

    def test_el_integrador_devuelve_la_relacion(self):
        servicio = _servicio(_app(capacidades=[_cap("click")]))
        servicio._map_loader = lambda clave: MAPA
        relacion = _integrador().get_ui_relation("Bloc de notas", service=servicio)
        assert relacion["map_states"] == 2


def test_un_permiso_concedido_con_jarvis_en_marcha_cuenta_sin_reiniciar():
    """El estado del sistema se guarda unos segundos, no para siempre."""
    escritorio = _Capacidades({Capability.SCREEN_CAPTURE: CapabilityStatus.SIN_PERMISO})
    lecturas: List[int] = []
    leer = escritorio.capabilities
    escritorio.capabilities = lambda: lecturas.append(1) or leer()  # type: ignore[method-assign]
    ahora = [100.0]
    servicio = PlanningCapabilityService(
        registry=_Registro(), desktop=escritorio, app_manager=SimpleNamespace(),
        launch_adapter=_Capacidades({}), clock=lambda: ahora[0])

    def captura() -> CapabilityStatus:
        return next(informe.status for informe in servicio._os_statuses().values())

    assert captura() == CapabilityStatus.SIN_PERMISO
    escritorio.estados[Capability.SCREEN_CAPTURE] = D
    ahora[0] += 5
    assert captura() == CapabilityStatus.SIN_PERMISO  # todavia vale lo leido
    assert len(lecturas) == 1
    ahora[0] += 60
    assert captura() == D
    servicio.refresh()
    captura()
    assert len(lecturas) == 3
