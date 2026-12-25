# -*- coding: utf-8 -*-
"""
Tests del servicio de apertura (`ApplicationLaunchService`) y de la
verificacion del adaptador (`ApplicationLaunchAdapter.verify`) en los casos de
aplicaciones de instancia unica o con proceso residente.

La frontera del SO (lista de procesos y de ventanas) se sustituye por dobles
que devuelven datos fijos; la decision que se prueba (que ventana se acepta,
que destino se lanza, que proceso pasa a ser propio) la toma el codigo real.
Se ejecutan en cualquier SO.
"""

from __future__ import annotations

import os
import threading
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from src.core.operation_errors import ErrorCode, IdempotencyRegistry
from src.desktop.platform_contract import WindowInfo
from src.hands.apps.application_preflight import ApplicationPreflight
from src.hands.apps.platform_launch import (
    RESOLUTION_ERROR,
    RESOLVED,
    TARGET_AUMID,
    TARGET_EXE,
    TARGET_LNK,
    ApplicationLaunchAdapter,
    ApplicationLaunchService,
    LaunchOutcome,
    LaunchPreflight,
    LaunchTarget,
    ResolutionOutcome,
    version_of,
)


class _Resultado:
    def __init__(self, value: Any, ok: bool = True) -> None:
        self.value = value
        self.ok = ok


class _EscritorioFalso:
    """Escritorio con ventanas fijas por PID."""

    def __init__(self, ventanas_por_pid: Dict[int, List[WindowInfo]]) -> None:
        self.ventanas_por_pid = ventanas_por_pid

    def list_windows(self, pid: Optional[int] = None, visible_only: bool = True) -> _Resultado:
        ventanas = [v for dueno, suyas in self.ventanas_por_pid.items() for v in suyas if pid in (None, dueno)]
        return _Resultado([v for v in ventanas if v.is_visible or not visible_only])

    def get_window(self, window_id: int) -> _Resultado:
        for ventanas in self.ventanas_por_pid.values():
            for ventana in ventanas:
                if int(ventana.window_id) == int(window_id):
                    return _Resultado(ventana)
        return _Resultado(None, ok=False)


def _ventana(window_id: int, pid: int) -> WindowInfo:
    return WindowInfo(window_id=window_id, pid=pid, is_visible=True)


def _destino(nombre_proceso: str = "navegador.exe") -> LaunchTarget:
    return LaunchTarget(
        identity="prueba", display_name="Navegador", target_type=TARGET_EXE,
        target="C:/Prueba/navegador.exe", platform="windows", source="prueba",
        process_names=[nombre_proceso],
    )


class TestVerificarVentanaNuevaDeProcesoExistente:
    """Instancia unica: la ventana nueva pertenece a un proceso que ya existia."""

    def _adaptador(self, monkeypatch, escritorio, pids_existentes):
        adaptador = ApplicationLaunchAdapter(desktop=escritorio, poll_interval=0.01)
        monkeypatch.setattr(
            ApplicationLaunchAdapter, "_pids_by_names", staticmethod(lambda names: set(pids_existentes))
        )
        monkeypatch.setattr(
            ApplicationLaunchAdapter, "_new_pids_by_names", staticmethod(lambda names, before, started: [])
        )
        return adaptador

    def test_acepta_solo_la_ventana_que_no_existia(self, monkeypatch):
        escritorio = _EscritorioFalso({100: [_ventana(1, 100), _ventana(2, 100)]})
        adaptador = self._adaptador(monkeypatch, escritorio, {100})
        resultado = adaptador.verify(
            None, _destino(), timeout=0.05,
            preexisting_pids=[100], preexisting_window_ids=[1],
        )
        assert resultado.success is True
        assert resultado.window.window_id == 2
        assert resultado.evidence["window_match"] == "nueva_ventana_de_proceso_existente"

    def test_sin_ventana_nueva_no_reutiliza_las_del_usuario(self, monkeypatch):
        escritorio = _EscritorioFalso({100: [_ventana(1, 100)]})
        adaptador = self._adaptador(monkeypatch, escritorio, {100})
        resultado = adaptador.verify(
            None, _destino(), timeout=0.05,
            preexisting_pids=[100], preexisting_window_ids=[1],
        )
        assert resultado.success is False
        assert resultado.window is None

    def test_sin_instantanea_previa_no_acepta_ventanas_de_procesos_existentes(self, monkeypatch):
        escritorio = _EscritorioFalso({100: [_ventana(2, 100)]})
        adaptador = self._adaptador(monkeypatch, escritorio, {100})
        resultado = adaptador.verify(
            None, _destino(), timeout=0.05,
            preexisting_pids=[100], preexisting_window_ids=None,
        )
        assert resultado.success is False


class _AdaptadorLanzamientoFalso(ApplicationLaunchAdapter):
    """Lanza sin crear procesos y verifica con una ventana fija."""

    def __init__(self, pid_lanzado: int, preexistentes: List[int], ventana: WindowInfo) -> None:
        super().__init__(desktop=_EscritorioFalso({ventana.pid: [ventana]}))
        self.pid_lanzado = pid_lanzado
        self.preexistentes = preexistentes
        self.ventana = ventana

    def launch(self, target, timeout=15.0, spawner=None, url_opener=None):
        return LaunchOutcome(
            True, pid=self.pid_lanzado, target=target, launched=True,
            evidence={"launch_started_at": 0.0, "preexisting_pids": list(self.preexistentes),
                      "preexisting_window_ids": []},
        )

    def verify(self, pid, identity=None, timeout=10.0, launch_started_at=None,
               preexisting_pids=None, preexisting_window_ids=None):
        return LaunchOutcome(
            True, pid=self.ventana.pid, window=self.ventana, target=identity,
            process_verified=True, window_verified=True,
        )


class TestProcesosPropios:
    """Solo un proceso creado por la apertura pasa a ser propio de JARVIS."""

    def test_proceso_preexistente_no_se_registra_como_propio(self):
        adaptador = _AdaptadorLanzamientoFalso(100, [100], _ventana(7, 100))
        servicio = ApplicationLaunchService(adapter=adaptador, registry=IdempotencyRegistry())
        resultado = servicio._launch_and_verify("navegador", _destino(), 1.0, "clave")
        assert resultado.success is True
        assert servicio._owned == {}

    def test_proceso_nuevo_se_registra_como_propio(self):
        adaptador = _AdaptadorLanzamientoFalso(200, [100], _ventana(7, 200))
        servicio = ApplicationLaunchService(adapter=adaptador, registry=IdempotencyRegistry())
        resultado = servicio._launch_and_verify("navegador", _destino(), 1.0, "clave")
        assert resultado.success is True
        assert servicio._owned == {"navegador": [200]}


class TestReaperturaTrasCerrarVentana:
    """La apertura recordada deja de valer si su ventana ya no existe."""

    def test_ventana_cerrada_invalida_la_apertura_previa(self, monkeypatch):
        ventana = _ventana(7, 300)
        adaptador = _AdaptadorLanzamientoFalso(300, [], ventana)
        registro = IdempotencyRegistry()
        servicio = ApplicationLaunchService(adapter=adaptador, registry=registro)
        monkeypatch.setattr(ApplicationLaunchAdapter, "_pid_alive", staticmethod(lambda pid: True))
        servicio._launch_and_verify("calc", _destino("calc.exe"), 1.0, "open_application:calc")
        hecho, _valor = registro.get("open_application:calc")
        assert hecho is True
        # La ventana se cierra; el proceso (p. ej. ApplicationFrameHost) sigue vivo.
        adaptador._desktop.ventanas_por_pid[300] = []
        hecho, _valor = registro.get("open_application:calc")
        assert hecho is False


class TestCatalogoComandoFueraDePath:
    """Un comando del catalogo que no esta en PATH se lanza por la ruta del preflight."""

    def _app(self, ejecutable: str) -> Any:
        return SimpleNamespace(
            name="Navegador", metadata={}, executable=ejecutable, url=None,
            login_required=False, preflight_requirements=["application_available"],
            get_capability=lambda nombre: None,
        )

    def _servicio(self, ruta_preflight: Optional[str]) -> ApplicationLaunchService:
        decision = {"allowed": True, "reason": "ok", "blocked_by": None,
                    "executable_path": ruta_preflight}
        preflight = SimpleNamespace(check=lambda datos: decision)
        return ApplicationLaunchService(
            adapter=ApplicationLaunchAdapter(desktop=None),
            preflight=preflight,
            is_open_checker=lambda nombre, app: False,
            registry=IdempotencyRegistry(),
        )

    def test_usa_la_ruta_resuelta_por_el_preflight(self, tmp_path):
        ejecutable = tmp_path / "navegador.exe"
        ejecutable.write_bytes(b"MZ")
        plan = self._servicio(str(ejecutable))._plan_catalog_app(
            "navegador", self._app("comando_que_no_existe_en_path_xyz")
        )
        assert isinstance(plan, LaunchTarget)
        assert plan.target_type == TARGET_EXE
        assert plan.target == str(ejecutable)
        assert plan.process_names[0] == "navegador.exe"

    def test_sin_ruta_del_preflight_no_esta_disponible(self):
        plan = self._servicio(None)._plan_catalog_app(
            "navegador", self._app("comando_que_no_existe_en_path_xyz")
        )
        assert isinstance(plan, LaunchOutcome)
        assert plan.success is False


class TestAbrirNoExigeSesionIniciada:
    """Abrir una aplicacion que declara login no depende del estado de sesion (11.3)."""

    def test_el_preflight_de_apertura_no_bloquea_por_login_y_la_evidencia_lo_conserva(self, tmp_path):
        ejecutable = tmp_path / "musica.exe"
        ejecutable.write_bytes(b"MZ")
        recibidos: List[Dict[str, Any]] = []

        def check(datos: Dict[str, Any]) -> Dict[str, Any]:
            recibidos.append(dict(datos))
            if datos.get("login_required"):
                return {"allowed": False, "reason": "sin sesion confirmada", "blocked_by": "login_unknown"}
            return {"allowed": True, "reason": "ok", "blocked_by": None, "executable_path": str(ejecutable)}

        servicio = ApplicationLaunchService(
            adapter=ApplicationLaunchAdapter(desktop=None),
            preflight=SimpleNamespace(check=check),
            is_open_checker=lambda nombre, app: False,
            registry=IdempotencyRegistry(),
        )
        app = SimpleNamespace(
            name="Musica", metadata={}, executable=str(ejecutable), url=None,
            login_required=True, preflight_requirements=[], get_capability=lambda nombre: None,
        )

        plan = servicio._plan_catalog_app("musica", app)

        assert isinstance(plan, LaunchTarget)
        assert recibidos[0]["login_required"] is False
        assert plan.evidence["preflight"]["details"]["login_required"] is True

    def test_el_preflight_de_calibracion_sigue_bloqueando_sin_sesion_confirmada(self):
        resultado = ApplicationPreflight().check({"name": "Musica", "login_required": True})

        assert resultado["allowed"] is False
        assert resultado["blocked_by"] == "login_unknown"


class _EscritorioQueCierra(_EscritorioFalso):
    """Escritorio que anota las ventanas que se le pide cerrar."""

    def __init__(self, ventanas_por_pid: Dict[int, List[WindowInfo]]) -> None:
        super().__init__(ventanas_por_pid)
        self.cerradas: List[int] = []

    def close_window(self, window_id: int) -> _Resultado:
        self.cerradas.append(int(window_id))
        return _Resultado(True)


class TestCancelarLaApertura:
    """Cancelar no lanza nada o cierra solo lo que JARVIS acaba de abrir (11.5)."""

    @pytest.fixture(autouse=True)
    def _sin_procesos_reales(self, monkeypatch):
        monkeypatch.setattr(ApplicationLaunchAdapter, "_pids_by_names", staticmethod(lambda names: set()))
        monkeypatch.setattr(
            ApplicationLaunchAdapter, "_new_pids_by_names", staticmethod(lambda names, before, started: [])
        )

    def _servicio(self, ejecutable: Any, escritorio: Any, spawner: Any, check: Any = None) -> ApplicationLaunchService:
        decision = {"allowed": True, "reason": "ok", "blocked_by": None, "executable_path": str(ejecutable)}
        app = SimpleNamespace(
            name="Musica", metadata={}, executable=str(ejecutable), url=None,
            login_required=False, preflight_requirements=[], get_capability=lambda nombre: None,
        )
        return ApplicationLaunchService(
            adapter=ApplicationLaunchAdapter(desktop=escritorio, poll_interval=0.01),
            app_manager=SimpleNamespace(get_application=lambda nombre: app),
            preflight=SimpleNamespace(check=check or (lambda datos: decision)),
            process_spawner=spawner,
            is_open_checker=lambda nombre, aplicacion: False,
            registry=IdempotencyRegistry(),
        )

    @staticmethod
    def _ejecutable(tmp_path: Any) -> Any:
        ejecutable = tmp_path / "musica.exe"
        ejecutable.write_bytes(b"MZ")
        return ejecutable

    def test_cancelada_antes_de_empezar_no_lanza_ni_consulta_nada(self, tmp_path):
        lanzados: List[Any] = []
        consultas: List[Any] = []
        evento = threading.Event()
        evento.set()
        servicio = self._servicio(
            self._ejecutable(tmp_path), _EscritorioQueCierra({}), lanzados.append,
            check=lambda datos: consultas.append(datos) or {"allowed": True},
        )

        resultado = servicio.open("musica", cancel_event=evento)

        assert resultado.success is False
        assert resultado.error.code == ErrorCode.CANCELLED
        assert resultado.evidence == {"cancelled": True, "launched": False}
        assert lanzados == []
        assert consultas == []

    def test_cancelada_durante_el_preflight_no_lanza(self, tmp_path):
        ejecutable = self._ejecutable(tmp_path)
        lanzados: List[Any] = []
        evento = threading.Event()

        def check(datos: Dict[str, Any]) -> Dict[str, Any]:
            del datos
            evento.set()  # llega la cancelacion mientras se comprueba
            return {"allowed": True, "reason": "ok", "blocked_by": None, "executable_path": str(ejecutable)}

        servicio = self._servicio(ejecutable, _EscritorioQueCierra({}), lanzados.append, check=check)

        resultado = servicio.open("musica", cancel_event=evento)

        assert resultado.error.code == ErrorCode.CANCELLED
        assert lanzados == []

    def test_cancelada_mientras_se_abria_cierra_solo_la_ventana_que_abrio_jarvis(self, tmp_path):
        propio = os.getpid()  # un proceso vivo que hace de aplicacion lanzada
        escritorio = _EscritorioQueCierra({propio: [_ventana(7, propio)], 999: [_ventana(8, 999)]})
        evento = threading.Event()

        def spawner(argv: Any) -> Any:
            del argv
            evento.set()  # el usuario cancela con la aplicacion ya lanzandose
            return SimpleNamespace(pid=propio)

        servicio = self._servicio(self._ejecutable(tmp_path), escritorio, spawner)

        resultado = servicio.open("musica", timeout=0.2, cancel_event=evento)

        assert resultado.success is False
        assert resultado.error.code == ErrorCode.CANCELLED
        assert resultado.evidence["closed_windows"] == [7]
        assert escritorio.cerradas == [7]  # la ventana 8, de otro proceso, no se toca

    def test_sin_cancelar_la_apertura_no_cierra_nada(self, tmp_path):
        propio = os.getpid()
        escritorio = _EscritorioQueCierra({propio: [_ventana(7, propio)]})
        servicio = self._servicio(
            self._ejecutable(tmp_path), escritorio, lambda argv: SimpleNamespace(pid=propio)
        )

        resultado = servicio.open("musica", timeout=0.2, cancel_event=threading.Event())

        assert resultado.success is True
        assert resultado.window.window_id == 7
        assert escritorio.cerradas == []


class TestAperturaRecordada:
    """Una apertura previa solo se reutiliza mientras su ventana siga a la vista (o minimizada)."""

    @pytest.mark.parametrize(("estado", "vale"), [
        ({"is_visible": True}, True),
        ({"is_visible": False, "is_minimized": True}, True),
        ({"is_visible": False}, False),
        ({"is_visible": False, "is_minimized": True, "extra": {"minimized_source": "cg_offscreen"}}, False),
    ], ids=["a la vista", "minimizada", "escondida", "escondida en macOS"])
    def test_una_ventana_escondida_no_se_reutiliza(self, estado, vale):
        """Una aplicacion de la Store cerrada deja su ventana, y su proceso, escondidos."""
        propio = os.getpid()
        ventana = WindowInfo(window_id=7, pid=propio, **estado)
        registro = IdempotencyRegistry()
        servicio = ApplicationLaunchService(
            adapter=ApplicationLaunchAdapter(desktop=_EscritorioFalso({propio: [ventana]})), registry=registro)

        servicio._remember_success("clave", LaunchOutcome(True, pid=propio, window=ventana))

        assert registro.get("clave")[0] is vale


class _AdaptadorQueSale(ApplicationLaunchAdapter):
    """macOS: cerrar la ventana no sale del programa; hay que pedirselo."""

    outlives_its_windows = True

    def __init__(self, escritorio: Any) -> None:
        super().__init__(desktop=escritorio, poll_interval=0.05)
        self.vivos = {100}
        self.pedidos: List[int] = []

    def quit_process(self, pid: int) -> bool:
        self.pedidos.append(pid)
        self.vivos.discard(pid)
        return True

    def _pid_alive(self, pid: Optional[int]) -> bool:  # type: ignore[override]
        return pid in self.vivos


class TestSalirDeLoPropio:
    def _servicio(self, ventanas: List[WindowInfo], abierto_por_jarvis: bool = True) -> ApplicationLaunchService:
        servicio = ApplicationLaunchService(
            adapter=_AdaptadorQueSale(_EscritorioFalso({100: ventanas})), registry=IdempotencyRegistry())
        if abierto_por_jarvis:
            servicio._remember_owned("Notas", 100, _ventana(1, 100))
        return servicio

    def test_sin_ventanas_se_le_pide_salir_y_se_olvida(self):
        servicio = self._servicio([WindowInfo(window_id=9, pid=100, is_visible=False)])

        assert servicio.quit_own("notas") is True
        assert servicio.adapter.pedidos == [100]
        assert servicio._owned == {}

    def test_con_una_ventana_abierta_no_se_toca(self):
        servicio = self._servicio([_ventana(2, 100)])

        assert servicio.quit_own("notas", timeout=0.0) is False
        assert servicio.adapter.pedidos == []

    def test_lo_que_no_abrio_jarvis_no_se_toca(self):
        """Tampoco si abrio una ventana en un programa que ya estaba en marcha."""
        servicio = self._servicio([], abierto_por_jarvis=False)
        servicio.registry.mark_success(
            servicio.OPEN_KEY_PREFIX + "notas", LaunchOutcome(True, pid=100, window=_ventana(1, 100)))

        assert servicio.quit_own("notas", timeout=0.0) is False
        assert servicio.adapter.pedidos == []

    def test_en_windows_no_hace_falta(self):
        servicio = self._servicio([])
        servicio.adapter.outlives_its_windows = False

        assert servicio.quit_own("notas") is False
        assert servicio.adapter.pedidos == []


class TestVersionDeLoAbierto:
    def test_la_del_destino_es_la_que_vale(self):
        destino = _destino()
        destino.evidence["version"] = "17.2"

        assert version_of(LaunchOutcome(True, pid=os.getpid(), target=destino)) == "17.2"

    def test_si_no_la_dice_se_lee_del_ejecutable_en_marcha(self, monkeypatch):
        monkeypatch.setattr("src.hands.apps.platform_launch.sys", SimpleNamespace(platform="win32"))
        monkeypatch.setattr(
            "src.hands.apps.application_launch_classifier.leer_version_archivo_windows",
            lambda ruta: {"ProductVersion": "143.0.1"})

        assert version_of(LaunchOutcome(True, pid=os.getpid())) == "143.0.1"
        assert version_of(LaunchOutcome(True)) == ""


class TestAccesoDirectoQueArrancaOtroPrograma:
    """Discord y Slack: el acceso directo lleva a Update.exe, que abre el programa y termina."""

    def test_se_reconoce_por_la_ventana_nueva(self, monkeypatch):
        monkeypatch.setattr(ApplicationLaunchAdapter, "_new_pids_by_names",
                            staticmethod(lambda names, before, started: [300]))
        escritorio = _EscritorioFalso({200: [WindowInfo(window_id=4, pid=200, title="Musica", is_visible=True),
                                             WindowInfo(window_id=5, pid=200, title="Amigos - Discord", is_visible=True)]})
        destino = LaunchTarget(
            identity="prueba", display_name="Discord", target_type=TARGET_LNK, target="C:/Menu/Discord.lnk",
            platform="windows", source="prueba", process_names=["Update.exe"])

        resultado = ApplicationLaunchAdapter(desktop=escritorio, poll_interval=0.01).verify(
            None, destino, timeout=0.05, preexisting_window_ids=[4])

        assert resultado.success is True
        assert resultado.window.window_id == 5


class TestProcesoResidenteSinVentana:
    """`_running_without_window` solo es True con procesos reales y sin ventana."""

    def _servicio(self, escritorio) -> ApplicationLaunchService:
        return ApplicationLaunchService(
            adapter=ApplicationLaunchAdapter(desktop=escritorio), registry=IdempotencyRegistry()
        )

    def test_procesos_sin_ventana(self, monkeypatch):
        monkeypatch.setattr(ApplicationLaunchAdapter, "_pids_by_names", staticmethod(lambda names: {100}))
        servicio = self._servicio(_EscritorioFalso({100: []}))
        assert servicio._running_without_window(SimpleNamespace(executable="navegador.exe")) is True

    def test_procesos_con_ventana(self, monkeypatch):
        monkeypatch.setattr(ApplicationLaunchAdapter, "_pids_by_names", staticmethod(lambda names: {100}))
        servicio = self._servicio(_EscritorioFalso({100: [_ventana(1, 100)]}))
        assert servicio._running_without_window(SimpleNamespace(executable="navegador.exe")) is False

    def test_sin_procesos_no_decide_lanzar(self, monkeypatch):
        monkeypatch.setattr(ApplicationLaunchAdapter, "_pids_by_names", staticmethod(lambda names: set()))
        servicio = self._servicio(_EscritorioFalso({}))
        assert servicio._running_without_window(SimpleNamespace(executable="navegador.exe")) is False


# ---------------------------------------------------------------------------
# Ventanas de una aplicacion: identificar, y cerrar las suyas y solo las suyas (14.1)
# ---------------------------------------------------------------------------


class _EscritorioConCierre(_EscritorioFalso):
    """Escritorio que cierra de verdad (la ventana desaparece) y lo anota."""

    def __init__(self, ventanas_por_pid: Dict[int, List[WindowInfo]]) -> None:
        super().__init__(ventanas_por_pid)
        self.cerradas: List[int] = []

    def close_window(self, window_id: int) -> _Resultado:
        self.cerradas.append(int(window_id))
        for ventanas in self.ventanas_por_pid.values():
            ventanas[:] = [v for v in ventanas if int(v.window_id) != int(window_id)]
        return _Resultado(True)


class TestVentanasDeUnaAplicacion:
    """``windows_of`` identifica por la apertura vigente, por el proceso del catalogo o por el destino local."""

    EDITOR, AJENO = 100, 200  # procesos del editor y de otra aplicacion

    @pytest.fixture
    def escritorio(self) -> _EscritorioConCierre:
        return _EscritorioConCierre({
            self.EDITOR: [_ventana(1, self.EDITOR), _ventana(2, self.EDITOR)],
            self.AJENO: [_ventana(9, self.AJENO)],
        })

    def _servicio(self, monkeypatch, escritorio: Any, catalogo: Any = None, resuelve: Any = None,
                  registro: Any = None) -> ApplicationLaunchService:
        """Servicio con el catalogo dado; ``editor.exe`` es el proceso EDITOR y nada mas."""
        monkeypatch.setattr(
            ApplicationLaunchAdapter, "_pids_by_names",
            staticmethod(lambda names: {self.EDITOR} if "editor.exe" in {str(n).casefold() for n in names} else set()),
        )
        adaptador = ApplicationLaunchAdapter(desktop=escritorio, poll_interval=0.01)
        resoluciones: List[str] = []

        def resolver(nombre: str) -> Any:
            resoluciones.append(nombre)
            return resuelve(nombre) if resuelve else SimpleNamespace(resolved=False, target=None)

        adaptador.resolve = resolver  # type: ignore[method-assign]
        servicio = ApplicationLaunchService(
            adapter=adaptador,
            app_manager=SimpleNamespace(get_application=lambda nombre: (catalogo or {}).get(nombre.casefold())),
            registry=registro or IdempotencyRegistry(),
        )
        servicio.resoluciones = resoluciones  # type: ignore[attr-defined]
        return servicio

    def test_las_ventanas_son_las_del_proceso_que_declara_el_catalogo(self, monkeypatch, escritorio):
        catalogo = {"editor": SimpleNamespace(name="Editor", executable="C:/Apps/editor.exe")}
        servicio = self._servicio(monkeypatch, escritorio, catalogo)

        assert [v.window_id for v in servicio.windows_of("Editor")] == [1, 2]
        assert servicio.window_of("Editor").window_id == 1
        assert servicio.resoluciones == []  # con el catalogo basta: no se resuelve nada

    def test_sin_ejecutable_en_el_catalogo_valen_las_del_destino_local_y_se_resuelve_una_sola_vez(
            self, monkeypatch, escritorio):
        destino = _destino("editor.exe")
        servicio = self._servicio(
            monkeypatch, escritorio, {"editor": SimpleNamespace(name="Editor", executable=None)},
            resuelve=lambda nombre: SimpleNamespace(resolved=True, target=destino),
        )

        assert [v.window_id for v in servicio.windows_of("Editor")] == [1, 2]
        assert [v.window_id for v in servicio.windows_of("Editor")] == [1, 2]
        assert servicio.resoluciones == ["Editor"]

    def test_una_aplicacion_que_este_equipo_no_tiene_no_tiene_ventanas(self, monkeypatch, escritorio):
        servicio = self._servicio(monkeypatch, escritorio)

        assert servicio.windows_of("Desconocida") == []
        assert servicio.window_of("Desconocida") is None
        assert servicio.windows_of("  ") == []

    def test_la_ventana_de_la_apertura_vigente_cuenta_aunque_el_proceso_no_sea_el_del_catalogo(
            self, monkeypatch, escritorio):
        # Aplicacion alojada: su ventana (9) esta en un proceso anfitrion que no es su ejecutable.
        registro = IdempotencyRegistry()
        registro.mark_success(
            ApplicationLaunchService.OPEN_KEY_PREFIX + "calculadora",
            SimpleNamespace(window=_ventana(9, self.AJENO), target=None, pid=self.AJENO, reused_existing=False),
        )
        servicio = self._servicio(monkeypatch, escritorio, registro=registro)

        assert [v.window_id for v in servicio.windows_of("Calculadora")] == [9]

    def test_la_ventana_recordada_se_relee_con_su_estado_de_ahora(self, monkeypatch, escritorio):
        registro = IdempotencyRegistry()
        escritorio.ventanas_por_pid[self.AJENO][0].is_maximized = True  # la han maximizado despues de abrirla
        registro.mark_success(
            ApplicationLaunchService.OPEN_KEY_PREFIX + "calculadora",
            SimpleNamespace(window=_ventana(9, self.AJENO), target=None, pid=self.AJENO, reused_existing=False),
        )
        servicio = self._servicio(monkeypatch, escritorio, registro=registro)

        assert servicio.window_of("Calculadora").is_maximized is True

    def test_el_escritorio_y_la_barra_de_tareas_no_son_ventanas_de_la_aplicacion(self, monkeypatch, escritorio):
        escritorio.ventanas_por_pid[self.EDITOR].append(
            WindowInfo(window_id=3, pid=self.EDITOR, is_visible=True, extra={"class_name": "Progman"}))
        catalogo = {"editor": SimpleNamespace(name="Editor", executable="editor.exe")}
        servicio = self._servicio(monkeypatch, escritorio, catalogo)

        assert [v.window_id for v in servicio.windows_of("Editor")] == [1, 2]

    def test_del_explorador_solo_cuentan_las_carpetas(self, monkeypatch):
        """explorer.exe tambien es el escritorio, y sus piezas cambian con cada version de Windows."""
        def pieza(window_id: int, clase: str) -> WindowInfo:
            return WindowInfo(window_id=window_id, pid=self.EDITOR, is_visible=True, app_identity="explorer.exe",
                              extra={"class_name": clase})

        escritorio = _EscritorioFalso({self.EDITOR: [pieza(1, "Shell_TrayWnd"), pieza(2, "XamlExplorerHostIslandWindow")]})
        catalogo = {"explorador": SimpleNamespace(name="Explorador", executable="editor.exe")}
        servicio = self._servicio(monkeypatch, escritorio, catalogo)

        assert servicio.windows_of("Explorador") == []
        assert servicio.adapter.find_windows_for_pids([self.EDITOR]) is None  # abrirlo abre una carpeta

        escritorio.ventanas_por_pid[self.EDITOR].append(pieza(3, "CabinetWClass"))
        assert [v.window_id for v in servicio.windows_of("Explorador")] == [3]
        assert servicio.adapter.find_windows_for_pids([self.EDITOR]).window_id == 3

    def test_una_pagina_del_catalogo_no_se_queda_con_las_ventanas_del_navegador(self, monkeypatch, escritorio):
        catalogo = {
            "youtube": SimpleNamespace(name="YouTube", executable="chrome.exe", url="https://www.youtube.com"),
            # Como en el catalogo real: el navegador tambien declara una URL, pero es de tipo navegador.
            "chrome": SimpleNamespace(name="Chrome", type="browser", executable="chrome",
                                      url="https://chrome.google.com"),
        }
        servicio = self._servicio(monkeypatch, escritorio, catalogo)
        # El navegador es el proceso EDITOR de este escritorio.
        monkeypatch.setattr(ApplicationLaunchAdapter, "_pids_by_names", staticmethod(lambda names: {self.EDITOR}))

        assert [v.window_id for v in servicio.windows_of("Chrome")] == [1, 2]
        assert servicio.windows_of("YouTube") == []

    def test_un_fallo_pasajero_al_resolver_no_se_recuerda(self, monkeypatch, escritorio):
        respuestas = [
            SimpleNamespace(resolved=False, target=None, status=RESOLUTION_ERROR),
            SimpleNamespace(resolved=True, target=_destino("editor.exe"), status="resolved"),
        ]
        servicio = self._servicio(
            monkeypatch, escritorio, {"editor": SimpleNamespace(name="Editor", executable=None)},
            resuelve=lambda nombre: respuestas.pop(0),
        )

        assert servicio.windows_of("Editor") == []
        assert [v.window_id for v in servicio.windows_of("Editor")] == [1, 2]
        assert servicio.resoluciones == ["Editor", "Editor"]

    def test_sin_contrato_de_escritorio_no_se_identifica_nada(self, monkeypatch):
        servicio = self._servicio(
            monkeypatch, None, {"editor": SimpleNamespace(name="Editor", executable="editor.exe")})
        monkeypatch.setattr(servicio.adapter, "_get_desktop", lambda: None)

        assert servicio.windows_of("Editor") == []

    def test_cerrar_todas_cierra_las_de_la_aplicacion_y_ninguna_ajena(self, monkeypatch, escritorio):
        catalogo = {"editor": SimpleNamespace(name="Editor", executable="editor.exe")}
        servicio = self._servicio(monkeypatch, escritorio, catalogo)

        resultado = servicio.close("Editor", only_owned=False)

        assert resultado.success
        assert escritorio.cerradas == [1, 2]
        assert [v.window_id for v in escritorio.ventanas_por_pid[self.AJENO]] == [9]
        assert servicio.windows_of("Editor") == []

    @pytest.mark.parametrize(("extra", "cuenta"), [
        ({"minimized_source": "ax"}, True),
        ({"minimized_source": "cg_offscreen"}, False),
        ({"is_cloaked": True, "class_name": "OpusApp"}, True),
        ({"is_cloaked": True, "class_name": "ApplicationFrameWindow"}, False),
        ({"is_cloaked": False, "class_name": "MSCTFIME UI"}, False),
    ], ids=["minimizada en macOS", "auxiliar en macOS", "en otro escritorio de Windows", "de la Store suspendida",
            "auxiliar en Windows"])
    def test_al_cerrar_cuentan_las_que_no_se_ven(self, monkeypatch, extra, cuenta):
        """Sin ellas se terminaria el proceso con el documento sin guardar."""
        ventana = WindowInfo(window_id=4, pid=self.EDITOR, title="Informe", is_minimized=True, extra=extra)
        escritorio = _EscritorioConCierre({self.EDITOR: [ventana]})
        servicio = self._servicio(
            monkeypatch, escritorio, {"editor": SimpleNamespace(name="Editor", executable="editor.exe")})

        assert servicio.windows_of("Editor") == []
        assert bool(servicio.windows_of("Editor", include_hidden=True)) is cuenta
        servicio.close("Editor", only_owned=False)
        assert escritorio.cerradas == ([4] if cuenta else [])

    def test_cerrar_solo_lo_propio_no_toca_las_ventanas_que_abrio_el_usuario(self, monkeypatch, escritorio):
        catalogo = {"editor": SimpleNamespace(name="Editor", executable="editor.exe")}
        servicio = self._servicio(monkeypatch, escritorio, catalogo)

        resultado = servicio.close("Editor")

        assert not resultado.success
        assert escritorio.cerradas == []

    def test_lo_que_abrio_otro_servicio_de_la_sesion_tambien_es_propio(self, monkeypatch, escritorio):
        registro = IdempotencyRegistry()
        registro.mark_success(
            ApplicationLaunchService.OPEN_KEY_PREFIX + "editor",
            SimpleNamespace(window=_ventana(2, self.EDITOR), target=None, pid=self.EDITOR, reused_existing=False),
        )
        servicio = self._servicio(monkeypatch, escritorio, registro=registro)

        resultado = servicio.close("Editor")

        assert resultado.success
        assert escritorio.cerradas == [2]  # la 1 la abrio el usuario

    def test_una_apertura_que_reutilizo_la_ventana_del_usuario_no_es_propia(self, monkeypatch, escritorio):
        registro = IdempotencyRegistry()
        registro.mark_success(
            ApplicationLaunchService.OPEN_KEY_PREFIX + "editor",
            SimpleNamespace(window=_ventana(1, self.EDITOR), target=None, pid=self.EDITOR, reused_existing=True),
        )
        servicio = self._servicio(monkeypatch, escritorio, registro=registro)

        assert not servicio.close("Editor").success
        assert escritorio.cerradas == []


class _AdaptadorQueResuelve(ApplicationLaunchAdapter):
    """Resuelve siempre al mismo destino y lo da por bueno; no lanza nada."""

    def __init__(self, destino: LaunchTarget, escritorio: Any = None) -> None:
        super().__init__(desktop=escritorio)
        self.destino = destino
        self.pedidos: List[str] = []

    def resolve(self, name: str) -> ResolutionOutcome:
        self.pedidos.append(name)
        return ResolutionOutcome(RESOLVED, self.destino, [self.destino])

    def preflight(self, target: LaunchTarget) -> LaunchPreflight:
        return LaunchPreflight(True, "ok")


class TestProgramaDelCatalogoSinDestinoPropio:
    def test_si_el_preflight_no_lo_encuentra_se_busca_en_el_equipo_antes_de_decir_que_falta(self):
        """Chrome y Spotify piden ``application_available`` y su comando no esta en PATH."""
        adaptador = _AdaptadorQueResuelve(_destino())
        servicio = ApplicationLaunchService(
            adapter=adaptador,
            preflight=SimpleNamespace(check=lambda datos: {
                "allowed": False, "reason": "sin ejecutable", "blocked_by": "executable_not_resolved"}),
            is_open_checker=lambda nombre, app: False,
            registry=IdempotencyRegistry(),
        )
        app = SimpleNamespace(
            name="Navegador", metadata={}, executable="comando_que_no_existe_en_path_xyz", url="https://example.com",
            login_required=False, preflight_requirements=["application_available"], get_capability=lambda nombre: None)

        plan = servicio._plan_catalog_app("navegador", app)

        assert plan is adaptador.destino
        assert adaptador.pedidos == ["navegador"]

    @pytest.mark.parametrize("ejecutable", ["comando_que_no_existe_en_path_xyz", None])
    def test_si_su_destino_en_este_equipo_ya_esta_abierto_se_reutiliza_su_ventana(self, monkeypatch, ejecutable):
        """En macOS todo se resuelve asi: relanzar lo que ya estaba abierto acababa en un error tras 15 segundos."""
        adaptador = _AdaptadorQueResuelve(_destino(), _EscritorioFalso({100: [_ventana(7, 100)]}))
        monkeypatch.setattr(adaptador, "find_running", lambda target: [100])
        servicio = ApplicationLaunchService(
            adapter=adaptador,
            preflight=SimpleNamespace(check=lambda datos: {
                "allowed": False, "reason": "sin ejecutable", "blocked_by": "executable_not_resolved"}),
            is_open_checker=lambda nombre, app: True,
            registry=IdempotencyRegistry(),
        )
        app = SimpleNamespace(name="Navegador", metadata={}, executable=ejecutable, url=None, login_required=False,
                              preflight_requirements=[], get_capability=lambda nombre: None)

        plan = servicio._plan_catalog_app("navegador", app)

        assert isinstance(plan, LaunchOutcome) and plan.reused_existing is True
        assert plan.window is not None and plan.window.window_id == 7


@pytest.mark.parametrize("nombre", ["..\\..\\algo", "C:\\Descargas\\algo", "/Applications/Algo.app", "D:algo"])
def test_no_se_abre_por_ruta(nombre):
    adaptador = _AdaptadorQueResuelve(_destino())
    servicio = ApplicationLaunchService(
        adapter=adaptador, registry=IdempotencyRegistry(),
        app_manager=SimpleNamespace(get_application=lambda nombre: None))
    resultado = servicio.open(nombre)
    assert resultado.success is False
    assert resultado.error is not None and resultado.error.code == ErrorCode.INVALID_ARGUMENT
    assert adaptador.pedidos == []


def test_un_paquete_ya_abierto_se_reutiliza_por_su_ventana(monkeypatch):
    """Configuracion o Store no dan nombre de proceso y relanzarlas no abre otra ventana."""
    destino = LaunchTarget(
        identity="paquete:x", display_name="Configuracion", target_type=TARGET_AUMID, target="ms.settings!App",
        platform="windows", source="prueba", app_id="ms.settings!App", process_names=[])
    adaptador = _AdaptadorQueResuelve(destino, _EscritorioFalso({50: [_ventana(8, 50)]}))
    monkeypatch.setattr(adaptador, "find_running", lambda target: [])
    monkeypatch.setattr(adaptador, "windows_of_target", lambda target: [_ventana(8, 50)])
    servicio = ApplicationLaunchService(adapter=adaptador, registry=IdempotencyRegistry())

    plan = servicio._plan_discovered_app("configuracion")

    assert isinstance(plan, LaunchOutcome)
    assert plan.reused_existing is True
    assert plan.window is not None and plan.window.window_id == 8
