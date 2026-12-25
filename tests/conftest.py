# -*- coding: utf-8 -*-
"""
Configuracion de recoleccion de la suite de tests de JARVIS.

tests/ replica la estructura de src/ (por ejemplo src/hands/apps/ ->
tests/hands/apps/). Ver docs/readme/README_TESTS.md.

Se anaden la raiz del proyecto y src/ a sys.path para que los tests funcionen
desde cualquier profundidad de carpeta. Todos los imports usan el prefijo
"src." (from src.core.config import ...).
"""

import ctypes
import logging
import os
import sys
import tempfile
import threading

import pytest  # noqa: E402

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_TESTS_DIR)
_SRC_DIR = os.path.join(_ROOT_DIR, "src")

# CWD original (se captura al importar el conftest, antes de cualquier sandbox)
_CWD_ORIGINAL = os.getcwd()

# Raiz del proyecto en el path -> "from src.x import Y" y "from tests.helpers import Y"
for _path in (_SRC_DIR, _ROOT_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)


# ---------------------------------------------------------------------------
# AISLAMIENTO DEL CWD (sandbox global de la suite)
# ---------------------------------------------------------------------------
# Varios modulos (sobre todo los de src/experimental/) escriben con RUTAS
# RELATIVAS ('data/knowledge_graph.json', 'data/improvement_rules.json',
# 'models/...') resueltas contra el CWD. Sin un sandbox, la suite modificaria el
# `data/` de PRODUCCION del repo.
#
# Se ejecuta toda la sesion dentro de un temporal, de modo que ninguna ruta
# relativa al CWD pueda tocar el repo. Las rutas ABSOLUTAS (calculadas con
# __file__) siguen apuntando a produccion, que es lo que los tests deben leer.
_SANDBOX_DIR = tempfile.mkdtemp(prefix="jarvis_pytest_sandbox_")
for _sub in ("data", "models", "logs", "config"):
    os.makedirs(os.path.join(_SANDBOX_DIR, _sub), exist_ok=True)

_SANDBOX_ACTIVO = False


def pytest_configure(config):
    """Absolutiza los argumentos de coleccion y activa el sandbox.

    pytest resuelve los argumentos de coleccion de forma RELATIVA al CWD
    durante la recoleccion, que ocurre DESPUES de este hook. Por eso las
    rutas se absolutizan ANTES de cambiar el CWD (y siempre contra el CWD
    original, no contra el sandbox).
    """
    global _SANDBOX_ACTIVO
    if not _SANDBOX_ACTIVO:
        for _i, _arg in enumerate(config.args):
            if not isinstance(_arg, str) or _arg.startswith("-"):
                continue
            _head, _sep, _tail = _arg.partition("::")
            _cand = os.path.join(_CWD_ORIGINAL, _head)
            if os.path.exists(_cand):
                config.args[_i] = _cand + _sep + _tail
        # --ignore tambien se resuelve al recolectar, ya dentro del sandbox: relativo no ignoraba nada.
        config.option.ignore = [os.path.join(_CWD_ORIGINAL, _ruta) for _ruta in config.option.ignore or []]
        _SANDBOX_ACTIVO = True
        _activar_catalogo_memoria_de_prueba()
    os.chdir(_SANDBOX_DIR)


# Pruebas que abren y cierran programas de Windows de verdad (o miran sus rutas) y
# no comprueban ellas mismas si pueden ejecutarse. En otro sistema solo podian fallar.
_ABREN_PROGRAMAS_DE_WINDOWS = frozenset({
    "test_aplicacion_ya_abierta_entorno_real.py",
    "test_apertura_aplicacion_cerrada_entorno_real.py",
    "test_apertura_aplicaciones_inocuas_entorno_real.py",
    "test_adaptive_capture_gui_real.py",
    "test_casos_edge_lanzamiento_entorno_real.py",
    "test_ciclo_completo_apertura_cerrar_entorno_real.py",
    "test_ciclo_vida_gui_entorno_real.py",
    "test_detectar_ventana_por_proceso_entorno_real.py",
    "test_espera_ventana_timeout_entorno_real.py",
    "test_estados_lanzamiento_aplicacion_entorno_real.py",
    "test_lanzamiento_discord_entorno_real.py",
    "test_verificar_ventana_visible_aplicacion_entorno_real.py",
})
_SOLO_WINDOWS = frozenset({
    "test_clasificacion_tipos_lanzamiento_entorno_real.py",
    "test_inventario_no_altera_entidades_entorno_real.py",
    "test_matriz_sistemas_operativos_adaptadores_entorno_real.py",
    "test_registro_candidato_autorizado_entorno_real.py",
})
# Clases y pruebas sueltas que necesitan algo que solo hay en Windows (dxcam, user32, los .exe del
# inventario) o en ese PC (su segundo monitor). El resto de su fichero vale en los dos sistemas.
_PARTES_SOLO_WINDOWS = {
    # El preflight de un .exe: en macOS la misma llamada busca un .app, y eso tiene sus propias pruebas.
    "test_application_preflight.py": {
        "TestCheckElevationRejection", "TestElevacionNoPermedidaManifest", "TestUiAccessNoPermedido",
        "TestDestinoEjecucionNoVerificable", "test_check_normal_app_passes_preflight",
        "test_check_unresolved_executable_without_url_is_rejected",
        "test_check_unresolved_executable_with_valid_app_id_is_allowed_for_package",
        "test_check_resolved_executable_that_is_directory_is_rejected",
        "test_check_resolved_executable_nonexistent_path_is_rejected",
        "test_check_application_returns_preflight_result", "test_safe_app",
        "test_manifiesto_real_notepad_es_asinvocador", "test_destino_real_notepad_es_valido"},
    "test_application_preflight_availability.py": {"test_available_app"},
    "test_application_entities_sqlite_registro_real.py": {
        "test_existen_candidatos_exe_en_sqlite_real", "test_auto_registro_candidatos_reales_sqlite"},
    "test_dxcam_capture_core.py": {
        "TestAdaptiveCaptureReal", "test_evaluate_dxgi_available_on_this_machine", "test_evaluate_winrt_not_available",
        "test_cursor_position_via_os_api", "test_capture_monitor_devuelve_frame_real",
        "test_capture_region_devuelve_frame_real", "test_mss_captura_monitor_secundario_real",
        "test_dxcam_no_disponible_degrada_a_mss_real"},
    "test_dxcam_capture_integration.py": {
        "test_init_con_dxcam_marca_disponible", "test_cursor_position_via_api_del_so",
        "test_mss_captura_monitor_secundario_real"},
    "test_element_classification_integration.py": {"TestClasificacionIntegracionNotepad"},
    "test_preflight_gatekeeper_entorno_real.py": {"test_directorio_no_es_lanzable"},
    "test_visual_ui_detector_fusion.py": {
        "TestVisualUIDetectorFusionNotepadReal", "TestVisualUIDetectorFusionQwen3VLReal",
        "TestIntegracionUIAVisualFixtureReal"},
}


def _solo_windows(item) -> bool:
    nombres = {item.name.partition("[")[0], getattr(getattr(item, "cls", None), "__name__", "")}
    return item.path.name in _SOLO_WINDOWS or bool(nombres & _PARTES_SOLO_WINDOWS.get(item.path.name, set()))


def pytest_collection_modifyitems(items):
    """Salta esas pruebas fuera de Windows y, las que abren programas, sin JARVIS_TEST_GUI_REAL=1."""
    en_windows = sys.platform == "win32"
    con_gui = en_windows and os.environ.get("JARVIS_TEST_GUI_REAL") == "1"
    for item in items:
        nombre = item.path.name
        if not en_windows and _solo_windows(item):
            item.add_marker(pytest.mark.skip(reason="solo Windows"))
        elif nombre in _ABREN_PROGRAMAS_DE_WINDOWS and not con_gui:
            item.add_marker(pytest.mark.skip(reason="abre programas de Windows: requiere JARVIS_TEST_GUI_REAL=1"))


def pytest_sessionfinish(session, exitstatus):
    """Vuelve al sandbox: pytest restaura el CWD original en su `finally`.

    `pytest.main.wrap_session` hace `os.chdir(session.startpath)` ANTES de
    llamar a este hook. Los hilos de los loggers siguen vivos y escriben
    `logs/jarvis_logs.db` con ruta RELATIVA, de modo que al restaurarse el
    CWD del repo terminarian escribiendo en `logs/` de PRODUCCION.
    """
    os.chdir(_SANDBOX_DIR)
    # Cierra el servidor Ollama de la sesion si lo arranco algun test (nunca
    # uno que ya estuviera en marcha). Solo si algun test lo pidio.
    _sesion_ollama = sys.modules.get("tests.helpers.ollama_session")
    if _sesion_ollama is not None:
        _sesion_ollama.cerrar_servidor_ollama_de_sesion()
    # Al cerrar la sesion, pytest ya ha cerrado el stream de captura: los
    # `__del__` de los singletons de `utils` loguean a un fichero cerrado y
    # Python imprime "--- Logging error ---" (ruido de apagado, no un fallo).
    logging.raiseExceptions = False


# ---------------------------------------------------------------------------
# UNA PRUEBA COLGADA NO DEJA SIN PASAR LAS DEMAS
# ---------------------------------------------------------------------------
# `scripts/prueba_global.py` pasa `-o faulthandler_timeout=N`: a los N segundos de una
# misma prueba, pytest se cierra entero y se pierde lo que llevaba hecho. Un minuto antes
# se corta aqui solo esa prueba. Pasando pytest a mano no hay limite.
class PruebaColgada(pytest.fail.Exception):
    """Como ``pytest.fail``: no es una ``Exception``, y ningun ``except Exception`` del codigo se la queda."""

    def __init__(self):
        super().__init__("la prueba ha pasado del tiempo que tiene y se ha cortado")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item):
    limite = float(item.config.getini("faulthandler_timeout") or 0) - 60
    if limite <= 0:
        return (yield)
    # Salta en el hilo de la prueba en cuanto vuelva a ejecutar Python. Parada dentro de una llamada al
    # sistema no se entera: para eso queda el cierre de pytest.
    aviso = threading.Timer(limite, ctypes.pythonapi.PyThreadState_SetAsyncExc,
                            (ctypes.c_ulong(threading.get_ident()), ctypes.py_object(PruebaColgada)))
    aviso.daemon = True
    aviso.start()
    try:
        return (yield)
    finally:
        aviso.cancel()


# ---------------------------------------------------------------------------
# SERVIDOR OLLAMA COMPARTIDO POR LA SESION
# ---------------------------------------------------------------------------
# Los tests que usan Ollama real piden esta fixture (o, si son GUI y solo
# deben arrancarlo cuando de verdad se ejecutan, llaman directamente a
# `tests.helpers.ollama_session.servidor_ollama_de_sesion`). El primero
# arranca `ollama serve` si no responde y los demas reutilizan ese servidor;
# se cierra en `pytest_sessionfinish`, al salir del proceso o, si pytest muere
# de golpe, por el vigilante de `src/core/ollama_server.py`. Un servidor que
# ya estaba en marcha se reutiliza y nunca se cierra.
@pytest.fixture(scope="session")
def ollama_server():
    from tests.helpers.ollama_session import servidor_ollama_de_sesion

    return servidor_ollama_de_sesion()


# ---------------------------------------------------------------------------
# AISLAMIENTO DE SINGLETONS GLOBALES ENTRE PRUEBAS (unidad 3.8.4.7.3)
# ---------------------------------------------------------------------------
# `get_application_manager()` (src/hands/apps/applications_core.py),
# `get_memory_manager()` (src/memory/storage.py) y
# `get_application_knowledge_integrator()` (src/hands/planner/application_integration.py)
# son singletons de proceso con estado mutable. El integrador guarda en
# `application_manager` una referencia al `ApplicationManager` en su `__init__`
# (linea 47), por lo que reiniciar solo `_app_manager` no basta: `Brain` y el
# `Planner` leen el catalogo a traves del integrador y seguirian viendo el
# manager previo. Una prueba que muta el catalogo -p. ej.
# `test_brain_consumer_with_minimal_app_in_catalog`, que agrega "testminapp"
# al catalogo del singleton y solo lo restaura en su `finally`- deja residuos
# que afectan a pruebas posteriores segun el orden de ejecucion.
#
# Este fixture `autouse` de ambito de funcion reinicia los tres singletons
# antes de CADA prueba y al finalizarla, de modo que:
#   * Cada prueba parte de un `ApplicationManager` fresco (catalogo limpio:
#     chrome/spotify + entidades reconstruidas del catalogo de memoria de la
#     prueba, ver `_catalogo_memoria_de_prueba`), sin residuos de pruebas
#     previas.
#   * Ninguna prueba debilita sus aserciones.
#   * El estado global compartido queda aislado, eliminando la falla por orden
#     de ejecucion y haciendo el resultado independiente del orden de pruebas.
#
# Nota: el `MemoryManager` del singleton se deja en None para que se recree
# con su ruta por defecto, porque
# `_initialize_applications() -> _load_custom_applications()` necesita leer
# `entities.json` (YouTube, GitHub, Twitch...) y pruebas como
# `test_application_consumers_real_model.py` dependen de ese catalogo.


# ---------------------------------------------------------------------------
# CATALOGO DE MEMORIA DE LAS PRUEBAS
# ---------------------------------------------------------------------------
# La ruta por defecto de `MemoryManager` es ABSOLUTA
# (`get_project_root() / "data" / "memory"`), asi que el sandbox del CWD no la
# cubre. `data/memory/` es de cada equipo (en el repositorio no va nada de ella):
# puede no existir, tener otro contenido o acumular escrituras de las pruebas.
#
# Lo mismo con lo demas que JARVIS guarda en `data/` al usarse: los costes
# aprendidos, el perfil de uso, la memoria de prediccion, la conversacional (con una copia de `data/knowledge/`, que solo se
# lee) y el identificador del equipo (con una copia del real, si existe, para que
# las pruebas de entorno real encuentren su inventario).
#
# Durante toda la sesion (desde `pytest_configure`, antes de la recoleccion y
# de los `setUpClass`), la ruta por defecto de `MemoryManager` apunta a un
# directorio temporal `data/memory/`. Antes de CADA prueba ese directorio se
# restaura como copia de `tests/fixtures/memoria/` (`entities.json`: catalogo
# de referencia de las pruebas, 32 aplicaciones -YouTube, Spotify, GitHub,
# Twitch, Google Chrome, Bloc de notas, Discord...- y tres streamers;
# `applications.json`: `{}`), de modo que ninguna prueba lee ni escribe el
# `data/memory/` real ni hereda escrituras de otra prueba. Las pruebas que leen
# ese fichero directamente obtienen su ruta, en tiempo de ejecucion, con
# `src.memory.storage.get_project_root() / "data" / "memory" / "entities.json"`.
# `MemoryManager(ruta)` con ruta explicita no cambia.
_RAIZ_MEMORIA_PRUEBA = tempfile.mkdtemp(prefix="jarvis_pytest_memoria_")
_FIXTURE_MEMORIA = os.path.join(_TESTS_DIR, "fixtures", "memoria")


_CONSERVAR_EN_DATA = ("knowledge", "machine_id")


def _restaurar_catalogo_memoria():
    import shutil

    data = os.path.join(_RAIZ_MEMORIA_PRUEBA, "data")
    for nombre in os.listdir(data) if os.path.isdir(data) else ():
        ruta = os.path.join(data, nombre)
        if nombre in _CONSERVAR_EN_DATA:
            continue
        if os.path.isdir(ruta):
            shutil.rmtree(ruta, ignore_errors=True)
            continue
        try:
            os.remove(ruta)
        except OSError:  # lo tiene abierto un hilo de la prueba anterior (Windows) o ya lo ha borrado el
            pass
    memoria = os.path.join(data, "memory")
    shutil.copytree(_FIXTURE_MEMORIA, memoria, dirs_exist_ok=True)
    return memoria


def _activar_catalogo_memoria_de_prueba():
    from pathlib import Path

    import shutil

    import src.hands.inventory.system_inventory as _inventory_mod  # noqa: E402
    import src.hands.planner.learning_system as _learning_mod  # noqa: E402
    import src.memory.application_usage as _usage_mod  # noqa: E402
    import src.memory.conversation as _conversation_mod  # noqa: E402
    import src.memory.prediction as _prediction_mod  # noqa: E402
    import src.memory.storage as _storage_mod  # noqa: E402

    _restaurar_catalogo_memoria()
    data = Path(_RAIZ_MEMORIA_PRUEBA) / "data"
    shutil.copytree(os.path.join(_ROOT_DIR, "data", "knowledge"), data / "knowledge", dirs_exist_ok=True)
    if _inventory_mod.MACHINE_ID_FILE.exists():
        shutil.copy(_inventory_mod.MACHINE_ID_FILE, data / "machine_id")
    _inventory_mod.MACHINE_ID_FILE = data / "machine_id"
    for _modulo in (_storage_mod, _conversation_mod, _prediction_mod, _learning_mod, _usage_mod):
        _modulo.get_project_root = lambda: Path(_RAIZ_MEMORIA_PRUEBA)
    # El catalogo de las pruebas es el de tests/fixtures/memoria: el inicial, vacio. Que exista, o cada
    # MemoryManager avisaria de que no lo encuentra.
    _storage_mod.SEED_CATALOG_NAME = "sin_catalogo_inicial.json"
    (data / "knowledge" / _storage_mod.SEED_CATALOG_NAME).write_text("[]", encoding="utf-8")


@pytest.fixture(autouse=True)
def _catalogo_memoria_de_prueba():
    from pathlib import Path

    memoria = _restaurar_catalogo_memoria()
    yield Path(memoria) / "entities.json"


@pytest.fixture(autouse=True)
def _reset_global_singletons_between_tests(_catalogo_memoria_de_prueba):
    import src.hands.apps.applications_core as _applications_core_mod  # noqa: E402
    import src.memory.storage as _storage_mod  # noqa: E402
    import src.hands.planner.application_integration as _app_integration_mod  # noqa: E402

    import src.hands.planner.learning_system as _learning_mod  # noqa: E402
    import src.memory.application_usage as _usage_mod  # noqa: E402
    import src.memory.prediction as _prediction_mod  # noqa: E402

    def _reiniciar():
        _applications_core_mod._app_manager = None
        _storage_mod._memory_manager = None
        _app_integration_mod._app_integrator = None
        # Lo aprendido en una prueba cambiaria los planes de la siguiente.
        _prediction_mod._enhanced_prediction_memory = None
        _learning_mod._learning_system = None
        _usage_mod._profile = None

    _reiniciar()

    yield

    # Teardown defensivo: si la prueba termina con error antes de restaurar el
    # estado ella misma, la siguiente prueba parte de singletons limpios.
    _reiniciar()


# ---------------------------------------------------------------------------
# LOGGING ACTIVO PARA LOS TESTS QUE COMPRUEBAN LOS REGISTROS
# ---------------------------------------------------------------------------
# Varios modulos de test silencian el ruido con `logging.disable(CRITICAL)`
# a nivel de modulo (se ejecuta durante la RECOLECCION, antes de cualquier
# test) o en fixtures de modulo/sesion que no lo restauran. Es estado global
# del proceso: en la suite completa deja `logging` desactivado para todos los
# tests posteriores y los que comprueban lo que se loguea reciben ''.
#
# Esta fixture (no autouse) reactiva `logging` solo durante el test que la
# pide y restaura despues el nivel de desactivacion previo, de modo que el
# resultado no depende de que otros modulos se recolecten o ejecuten antes.
@pytest.fixture
def logging_habilitado():
    previo = logging.root.manager.disable
    logging.disable(logging.NOTSET)
    try:
        yield
    finally:
        logging.disable(previo)
