# Tests de JARVIS (`tests/`)

Este documento explica como esta organizada la bateria de tests, como ejecutarla sin riesgos, que prueba cada fichero y que ficheros tocan el equipo real (aplicaciones, pantalla, inventario, modelos).

## Indice

1. [Antes de ejecutar nada](#1-antes-de-ejecutar-nada)
2. [Configuracion comun (`conftest.py`)](#2-configuracion-comun-conftestpy)
3. [Tipos de test y como reconocerlos](#3-tipos-de-test-y-como-reconocerlos)
4. [Como ejecutar cada grupo](#4-como-ejecutar-cada-grupo)
5. [Variables de entorno](#5-variables-de-entorno)
6. [Tests que tocan el equipo real](#6-tests-que-tocan-el-equipo-real)
7. [`tests/brain`](#7-testsbrain)
8. [`tests/ear`](#8-testsear)
9. [`tests/eyes`](#9-testseyes)
10. [`tests/memory` y `tests/helpers`](#10-testsmemory-y-testshelpers)
11. [`tests/hands`](#11-testshands)
12. [`tests/core` y `tests/experimental`](#12-testscore-y-testsexperimental)
13. [Scripts manuales (no los recoge pytest)](#13-scripts-manuales-no-los-recoge-pytest)
14. [Problemas conocidos de la bateria](#14-problemas-conocidos-de-la-bateria)
15. [Arranque, instalacion, automejora y herramientas](#15-arranque-instalacion-automejora-y-herramientas)
16. [La prueba global](#16-la-prueba-global)

---

## 1. Antes de ejecutar nada

- **Para probarlo todo de una vez** usa la prueba global de la [seccion 16](#16-la-prueba-global): se abre con doble clic y lo hace todo sola.
- **Ejecuta siempre desde la raiz del proyecto** (`JARVIS/`) con `python -m pytest ...`.
- **Las pruebas que abren programas se piden aparte.** Sin `JARVIS_TEST_GUI_REAL=1` se saltan; con ella, abren y cierran Mapa de caracteres, Bloc de notas, Calculadora, Edge o Discord. Algunas escriben en la base real `data/system_inventory.sqlite3`: mira la [seccion 6](#6-tests-que-tocan-el-equipo-real).
- **Los tests GUI se ejecutan de uno en uno.** Nunca en paralelo (no uses `pytest-xdist` con ellos).
- **Nunca ejecutes un escaneo completo del disco.** `test_escaneo_volumenes_locales_completo_entorno_real.py` esta desactivado para pytest y ademas exige una variable explicita.
- **Algunos tests son solo de Windows** (`_SOLO_WINDOWS` y `_PARTES_SOLO_WINDOWS` en `conftest.py`): en macOS se saltan solos.
- **Escritos sin ejecutar:** los marcados asi en las tablas, y todos los de la [seccion 15](#15-arranque-instalacion-automejora-y-herramientas), todavia no se han pasado en ningun equipo.

## 2. Configuracion comun (`conftest.py`)

No hay `pytest.ini`, `setup.cfg` ni `pyproject.toml`. Toda la configuracion esta en `tests/conftest.py`:

| Que hace | Detalle |
|---|---|
| Rutas de importacion | Anade `JARVIS/src` y `JARVIS/` a `sys.path`. Todos los tests importan con el prefijo `src.` (`from src.hands.apps.applications_core import ...`) y las utilidades con `from tests.helpers... import ...`. |
| Saltos por equipo | `pytest_collection_modifyitems` salta fuera de Windows los ficheros de `_SOLO_WINDOWS` y las clases y pruebas sueltas de `_PARTES_SOLO_WINDOWS` y, sin `JARVIS_TEST_GUI_REAL=1`, los de `_ABREN_PROGRAMAS_DE_WINDOWS`. |
| Lo aprendido y la conversacion | La memoria de conversacion, la predictiva, los costes aprendidos, el perfil de uso y el identificador del equipo apuntan tambien a la carpeta temporal, y el catalogo inicial se desactiva: ningun test lee ni escribe los del usuario. |
| Carpeta aislada | Crea una carpeta temporal `jarvis_pytest_sandbox_*` con `data/`, `models/`, `logs/` y `config/`, y cambia el directorio de trabajo a ella durante toda la sesion. Las rutas **relativas** que escriba el codigo acaban ahi y no en el proyecto. Las rutas **absolutas** (calculadas con `__file__` o `get_project_root()`) siguen apuntando a los datos reales. |
| Rutas de los argumentos | Convierte en absolutas las rutas que pasas a pytest antes de cambiar de carpeta, asi que `pytest tests/memory` funciona desde la raiz. |
| Catalogo de memoria de prueba | Desde `pytest_configure` (antes de recolectar y de cualquier `setUpClass`), la ruta por defecto de `MemoryManager` (`get_project_root()` de `src.memory.storage`) apunta a una carpeta temporal `jarvis_pytest_memoria_*`, cuyo `data/memory/` se restaura antes de cada test como copia de `tests/fixtures/memoria/` (`entities.json`: catalogo de referencia con 32 aplicaciones y 3 streamers; `applications.json`: `{}`). Ningun test lee ni escribe el `data/memory/` real, que es local de cada equipo y puede no existir. Los tests que leen ese `entities.json` directamente obtienen su ruta en tiempo de ejecucion con `src.memory.storage.get_project_root()`. `MemoryManager(ruta)` con ruta explicita no cambia. |
| Singletons | Un fixture automatico pone a `None` antes y despues de cada test el gestor de aplicaciones (`src.hands.apps.applications_core`), el `MemoryManager` (`src.memory.storage`) y el integrador de aplicaciones del planificador. |
| Logging activo bajo demanda | Fixture `logging_habilitado` (no automatica). Varios modulos silencian el ruido con `logging.disable(CRITICAL)` al importarse o en fixtures de modulo/sesion que no lo restauran, y eso deja `logging` desactivado para el resto de la suite. Los tests que comprueban lo que se loguea (`tests/core/test_log.py`, los de logs de `test_system_inventory.py`) piden esta fixture: reactiva `logging` durante el test y restaura despues el estado anterior. |
| Servidor Ollama de la sesion | Fixture `ollama_server` (ambito de sesion) sobre `tests/helpers/ollama_session.py`. El primer test que la pide comprueba si Ollama responde: si responde (por ejemplo, el del usuario) lo reutiliza y nunca lo cierra; si no, arranca `ollama serve` con `src/core/ollama_server.py` y todos los tests de la sesion usan ese mismo servidor. `pytest_sessionfinish` lo cierra (proceso y runners) al terminar; tambien se cierra al salir del proceso y, si pytest muere de golpe, lo cierra el vigilante del servidor. Los tests GUI que usan Qwen3-VL llaman a `servidor_ollama_de_sesion()` dentro del test para no arrancarlo cuando se saltan. |

No hay marcadores propios: los saltos se hacen en tiempo de ejecucion con `pytest.skip`, `unittest.skipUnless` o `unittest.SkipTest`.

`tests/` replica la estructura de `src/` (por ejemplo, `src/hands/apps/` -> `tests/hands/apps/`). Las de arranque e instalacion estan en `tests/deployment/` y las de los guiones de `scripts/`, en `tests/scripts/`.

## 3. Tipos de test y como reconocerlos

| Tipo | Que significa | Como reconocerlo |
|---|---|---|
| Unitario | Logica aislada; las dependencias externas son falsas (mocks) | Nombre normal `test_*.py`, usa `patch`/`MagicMock` |
| Integracion | Codigo real con ficheros o SQLite temporales (`tmp_path`) | Usa `tmp_path`, `tempfile` |
| Sistema real | Lee el sistema operativo o los datos reales del equipo, sin abrir ventanas | Suele llamarse `*_entorno_real.py` o `*_real.py` |
| GUI real | Abre aplicaciones, mueve ventanas, captura la pantalla | `*_entorno_real.py` de lanzamiento, o clases `...Real` con `JARVIS_TEST_GUI_REAL` |
| Modelo real | Llama a Ollama o carga Whisper | Nombre con `ollama_integration` / `ollama_multimodal` |
| Script manual | No lo recoge pytest; se ejecuta con `python fichero.py` | Nombres `verificacion_*`, `verify_*`, `_probe_*`, `_tmp_*` y las sondas `*_real.py` de `contextual_adaptation_engine/` |

Un `PASSED` de un test con mocks no demuestra que el componente real funcione. `src/core/test_result_categorizer.py` separa los resultados en `SIMULADO`, `UNIT_MOCKS`, `INTEGRACION_OS` y `APERTURA_GUI` para no mezclarlos.

## 4. Como ejecutar cada grupo

Desde `JARVIS/`:

```bash
python -m pytest tests/core tests/experimental tests/memory tests/helpers tests/brain
```

Seguros en cualquier sistema: no abren ventanas ni usan modelos.

```bash
python -m pytest tests/hands/planner
```

Planificador: solo logica.

```bash
python -m pytest tests/eyes --ignore=tests/eyes/capture/screen_capture/test_dxcam_capture_core.py --ignore=tests/eyes/capture/screen_capture/test_adaptive_capture_gui_real.py --ignore=tests/eyes/vision/vision/test_qwen3vl_ollama_multimodal_integration.py --ignore=tests/eyes/vision/vision/test_vision_chat_json_ollama_integration.py --ignore=tests/eyes/vision/vision/test_qwen3vl_detect_ui_elements_ollama_integration.py
```

Vision sin hardware especial ni Ollama.

```bash
python -m pytest tests/ear
```

Oido. No usa el microfono ni carga Whisper: los dos son dobles en `test_listener.py`.

```bash
python -m pytest tests/eyes/vision/vision/test_qwen3vl_ollama_multimodal_integration.py tests/eyes/vision/vision/test_vision_chat_json_ollama_integration.py tests/eyes/vision/vision/test_qwen3vl_detect_ui_elements_ollama_integration.py
```

Modelo real: necesita Ollama instalado y `qwen3-vl:8b-instruct` descargado. Si el servidor no esta en marcha, la fixture `ollama_server` lo arranca una vez para toda la sesion y lo cierra al terminar. Sin Ollama instalado o sin el modelo, **fallan** (no se saltan).

GUI real en Windows (abre un Bloc de notas en el monitor secundario de la derecha). En PowerShell, primero:

```powershell
$env:JARVIS_TEST_GUI_REAL = "1"
```

y despues, de uno en uno:

```bash
python -m pytest tests/eyes/detection/visual_ui_detector_fusion/test_visual_ui_detector_fusion.py
```

Para `tests/hands`, elige ficheros concretos segun la [seccion 11](#11-testshands). Ejecutar la carpeta entera en Windows abre aplicaciones reales.

Muchos ficheros tienen bloque `__main__` y se pueden lanzar con `python fichero.py`, pero entonces **no se aplica la carpeta aislada de `conftest.py`** y las rutas relativas escriben en el proyecto.

## 5. Variables de entorno

| Variable | Efecto |
|---|---|
| `JARVIS_TEST_GUI_REAL=1` | Activa las clases GUI reales de `tests/eyes/detection/visual_ui_detector_fusion/test_visual_ui_detector_fusion.py`, `tests/eyes/detection/visual_ui_detector_fusion/test_element_classification_integration.py` y `tests/hands/detection/test_window_evidence_validator.py` (sin ella se saltan). En `tests/eyes/capture/screen_capture/test_adaptive_capture_gui_real.py` es obligatoria: sin ella el test da **error**, no se salta. |
| `JARVIS_TEST_DESPLIEGUE_REAL=1` | Activa las pruebas de `tests/deployment/` que lanzan `main.py` de verdad, miran que puede hacer JARVIS en este escritorio y revisan las dependencias instaladas. No usan el microfono ni escanean el disco. |
| `JARVIS_APLICACIONES_ACEPTACION=paint;spotify` | Programas que abre y cierra `test_all_launchable_applications_acceptance_entorno_real.py` (con `JARVIS_TEST_GUI_REAL=1`). Solo esos; los que ya esten abiertos no se tocan. |
| `JARVIS_AUTORIZAR_ESCANEO_VOLUMEN_GLOBAL=1` | Necesaria para que el script manual `test_escaneo_volumenes_locales_completo_entorno_real.py` recorra la raiz de un volumen. Las reglas del proyecto prohiben usarla. |
| `OMNIPARSER_MODEL_PATH` | Ruta a `icon_detect_v3/model.pt` para la integracion real de OmniParser. Si no se da, se busca en la cache de Hugging Face. |
| `PADDLEOCR_MODEL_DIR` | Carpeta de modelos de PaddleOCR. Si no se da, se busca en `~/.paddlex/official_models`. |

Ningun test usa variables para activar Ollama, Whisper o el microfono.

## 6. Tests que tocan el equipo real

**Abren aplicaciones (Windows, con `JARVIS_TEST_GUI_REAL=1`):**

- Mapa de caracteres (`charmap.exe`): todos los `*_entorno_real.py` de lanzamiento/proceso/ventana y `test_ciclo_vida_gui_entorno_real.py`.
- Bloc de notas y Calculadora (ciclo completo) y Edge (solo existe y pasa el preflight): `test_apertura_aplicaciones_inocuas_entorno_real.py`.
- Bloc de notas: `test_aplicacion_ya_abierta_entorno_real.py`, `test_ui_automation_adapter.py`, `test_ui_automation_framework.py` (los dos ultimos lo maximizan en el monitor secundario).
- Discord: `test_lanzamiento_discord_entorno_real.py` (ruta de usuario fija).

Todos cierran solo el proceso que abrieron y comprueban que VS Code y las ventanas previas siguen igual. No envian teclado ni raton.

**Escriben en datos reales:**

- `test_lanzamiento_discord_entorno_real.py`: puede insertar Discord como candidato en `data/system_inventory.sqlite3`.
- `test_visual_ui_detector_fusion.py` (con GUI real): sobrescribe `tests/eyes/fixtures/informe_integracion_uia_visual_fixture_real.json` y anade lineas a `tests/eyes/fixtures/gui_tests.log`.
- Unos 15 tests de `tests/experimental/contextual_adaptation_engine/` crean el motor sin `data_dir` y usan la carpeta real `data/` (ruta absoluta). `test_goal_adaptation_production_data_clean.py` vigila que no queden restos de tests ahi.

**Leen datos reales (solo lectura):** varios tests de `tests/eyes` y `tests/hands` comprueban el contenido real de `data/knowledge/applications.json` y `data/knowledge/capabilities.json`, o leen `data/system_inventory.sqlite3`. Si esos datos cambian, esos tests fallan. El catalogo `data/memory/entities.json` no se lee: se usa el catalogo de memoria de prueba (ver la seccion 2).

**Ventanas del usuario:** ninguna prueba cierra una ventana que no haya abierto ella. Si el Bloc de notas ya estaba abierto y la ventana nueva comparte su proceso, se cierra solo esa ventana.

## 7. `tests/brain`

| Fichero | Que prueba | Tipo |
|---|---|---|
| `test_llm.py` | `Brain` (`src/brain/llm.py`): aliases de acciones, limpieza y parseo del JSON del modelo, deteccion de accion directa, ejecucion de objetivos, generacion de respuestas, guardas de imagen. | Unitario/integracion. El `Brain` es real (memoria, resolutor de entidades, registro de acciones) pero `ollama.chat` es falso: no conecta con Ollama. |
| `test_htn_integration.py` | `HTNBrainIntegration`: creacion y proceso de objetivos, estadisticas, serializacion, singleton. | Unitario; HTN real, ejecutor falso. |
| `test_clarification.py` | Canal de aclaracion: aceptar por palabras completas, elegir por nombre u ordinal, "no, Spotify", rechazo, cancelacion, caducidad, reintentos, una sola resolucion, solicitudes que salen del resultado o del error de una accion y el comando con el que `Brain._clarification_step` la reanuda. | Unitario (escrito sin ejecutar) |
| `test_voice_understanding.py` | `VoiceUnderstanding` con vocabulario sintetico, correcciones aprendidas en `tmp_path`, canal propio y LLM doblado: corrige y conserva el resto de la frase, pregunta con dos candidatos, confirma uno dudoso, aprende de la respuesta, dos dudas seguidas, politica de confianza, fallos del LLM; nunca ejecuta una accion. | Unitario (escrito sin ejecutar) |
| `test_transcript_disambiguation.py` | Segunda inferencia LLM: motivos para pedirla, validacion de la salida (entidad inventada, JSON invalido), modelo caido y timeout. | Unitario (escrito sin ejecutar) |
| `test_goal_htn_executor_entorno_real.py` | Goal -> `HTNManager` -> `TaskExecutor` -> `ActionRegistry` con `verify_target_monitor` sobre los monitores reales, contrastado con la enumeracion del adaptador de escritorio. | Equipo real, Windows y macOS; requiere `JARVIS_TEST_GUI_REAL=1` (escrito sin ejecutar) |
| `test_entity_goals.py` | Objetivos desde entidades con memoria en `tmp_path` y el modelo doblado: "abre X" y "cierra X" dan su objetivo y `think` devuelve la accion registrada; una frase compuesta o con monitor la decide el modelo; un streamer sin URL valida, una entidad desconocida o ambigua no crean objetivo; preferencias e historial desempatan; `HTNBrainIntegration` aprende del resultado del objetivo. | Unitario (escrito sin ejecutar) |
| `test_goal_runner.py` | El cerebro entrega el objetivo a quien lo ejecuta y solo por una via: con `goal_runner` `think` dice lo que el runner devuelve y nunca un `[CMD:`; si el runner no hizo nada cae al comando directo; un comando dentro de lo dicho sale neutralizado; si el runner falla no se repite; navegar sin runner da `navigate_to_url`; y las restricciones de la frase ("en la pantalla 2", "maximizada") solo crean objetivo con runner. | Unitario (escrito sin ejecutar) |
| `test_respuesta_libre.py` | Una pregunta se contesta con lo que dice el modelo, con Ollama cerrado se dice y un comando en la respuesta nunca se ejecuta. | Unitario (escrito sin ejecutar) |
| `test_paquete_brain.py` | Lo que exporta el paquete `src.brain`. | Unitario |

## 8. `tests/ear`

| Fichero | Que prueba | Tipo |
|---|---|---|
| `test_listener.py` | `src/ear/listener.py`: nodos de audio, calibracion, deteccion, grabacion y transcripcion; `Ear` (palabra de activacion, `listen`, procesado por lotes). | Unitario. El microfono y Whisper son dobles. Comprueba tambien que sin modelo se devuelve un fallo y no un texto inventado, y que se encuentra un microfono conectado despues o un permiso denegado a medias. |
| `test_correction.py` | `correct_transcript` (frase correcta intacta, lo aprendido, forma que suena igual, dos candidatos cercanos, nada fuera del vocabulario) y `apply_replacements` (sustituciones sobre la frase original). | Unitario (escrito sin ejecutar) |
| `test_asr_config.py` | Configuracion `asr` y `voice_understanding`: valores por defecto, `null` en campos no opcionales, valores invalidos, umbrales incoherentes. | Unitario (escrito sin ejecutar) |
| `test_evaluation.py` | Medidor del corpus de voz: WER por palabras y acierto de aplicacion e intencion antes y despues de la correccion. | Unitario (escrito sin ejecutar) |
| `test_paquete_ear.py` | Lo que exporta el paquete `src.ear`. | Unitario |

No hay ninguna prueba con microfono real.

## 9. `tests/eyes`

Subcarpetas: `capture/`, `vision/` y `detection/`, como `src/eyes/`. Las pruebas del modelo de elementos de interfaz estan en `tests/core/` y la de separacion entre conocimiento y coordenadas en `tests/hands/calibration/`.

| Fichero | Que prueba | Tipo |
|---|---|---|
| `capture/screen/test_screen.py` | `src/eyes/capture/screen.py`: `ApplicationState`, `ApplicationInfo`, `WorldState`, numeros de monitor, `ScreenAnalyzer`. | Unitario (algunos se saltan sin `pygetwindow`) |
| `capture/test_screen_capture.py` | `ScreenCapture` y `get_screen_capture`. | Unitario |
| `capture/screen_capture/test_formato_fallback_mss.py` | El respaldo mss de `DXcamCapture` devuelve el formato de dxcam (recorte a la region, RGB de 3 canales) y `grab()` vuelve a informar el backend de la camara. | Unitario (escrito sin ejecutar) |
| `capture/test_dxcam_capture_core.py` | `DXcamCapture`, `MssCapture`, paso de DXcam a mss, `AdaptiveCapture` y `evaluate_dxcam_backends`. | Unitario + hardware real. **Falla al cargarse si `dxcam` no esta instalado** (macOS). Las pruebas reales esperan un monitor principal 4K (3840x2160) y un segundo monitor. |
| `capture/test_dxcam_capture_integration.py` | Lo mismo, con camara falsa para el contrato y clases reales que se saltan si falta `dxcam`/`mss`. | Unitario + hardware real |
| `capture/test_adaptive_capture_gui_real.py` | Captura adaptativa real: rafaga al ocultar/restaurar un Bloc de notas en el monitor secundario. | GUI real, Windows. Requiere `JARVIS_TEST_GUI_REAL=1` (si no, error). Usa su propio fichero de bloqueo. |
| `vision/test_vision.py` | `src/eyes/vision/vision.py`: tipos de nodo, `VisionNode`, `UIElement`, `VisionResponse`, metodos de `Vision`. La deteccion se prueba sobre PNG reales: cajas 0..1000 convertidas a pixeles, cajas fuera de rango, invertidas o repetidas descartadas, maximo de elementos, JSON cortado recuperado, respuesta vacia o solo con razonamiento como error, imagen ilegible sin llamar al modelo, captura 4K reducida antes de enviarla (y cajas devueltas en pixeles originales) y ampliacion de `num_ctx` cuando la imagen no cabe. | Unitario (Ollama falso) |
| `capture/screen/test_vision_only.py` | `src/eyes/vision/vision_only.py` (vision simplificada). | Unitario |
| `vision/test_vision_opencv.py` | `VisionOpenCVProcessor` (recortes, normalizacion, cambios, bordes, ajuste de cajas) y deteccion con OpenCV; una prueba real captura el monitor 1. | Unitario + sistema real (se salta si no hay monitor) |
| `vision/test_vision_chat_json_response.py` | Extraccion de la respuesta de Ollama en `Vision._chat_json`, y registro de `done_reason`, razonamiento y avisos en `last_chat_info`. | Unitario |
| `vision/test_vision_chat_json_ollama_integration.py` | `Vision._chat_json` contra Ollama real (modelo por defecto, `qwen3-vl:8b-instruct`), hasta 3 intentos. | Modelo real (fixture `ollama_server`); falla si no hay Ollama |
| `vision/test_qwen3vl_semantic_interpretation.py` | `Vision.interpret_element_semantics` con Ollama falso. | Unitario |
| `vision/test_qwen3vl_ollama_multimodal_integration.py` | La misma funcion con el modelo por defecto real. | Modelo real (fixture `ollama_server`); falla si no hay Ollama |
| `vision/test_qwen3vl_detect_ui_elements_ollama_integration.py` | `Vision.detect_ui_elements` con el modelo por defecto real sobre una imagen sintetica de 3840x2000 con tres botones en posiciones conocidas: sin error, con elementos, cajas dentro de la imagen, captura reducida antes de enviarla y el centro de cada boton dentro del boton. Hasta 2 intentos; todas las comprobaciones en el mismo intento. | Modelo real (fixture `ollama_server`); falla si no hay Ollama |
| `hands/calibration/test_vision_calibration_integration.py` | Vision -> `CoordinateManager`/`UniversalVisualCalibrator`: los elementos de Chrome se resuelven a coordenadas calibradas validas para el planificador. | Integracion; usa el fixture `tests/hands/calibration/fixtures/macros_coords_formato_oficial.json` |
| `detection/visual_ui_detector_fusion/test_visual_ui_detector_fusion.py` | `VisualUIDetectorFusion`: fusion sin duplicados de UIA, OmniParser, OCR, OpenCV y Qwen3-VL; la interactividad solo con evidencia real. | Unitario (20 tests) + GUI real y Ollama real con `JARVIS_TEST_GUI_REAL=1`. Comparte un unico Bloc de notas por sesion y usa `tests/eyes/fixtures/_gui_lock.lock`. |
| `detection/visual_ui_detector_fusion/test_element_classification_integration.py` | Clasificacion de elementos sobre el arbol UIA real del Bloc de notas. | GUI real, Windows; se salta sin `JARVIS_TEST_GUI_REAL=1` |
| `capture/screen/test_application_state_enumeration.py` | Compara los enums `ApplicationState` de `screen.py` (5 valores) y `applications_core.py` (8 valores) y los estados de los JSON de conocimiento. | Inspeccion de datos reales |
| `capture/screen/test_application_state_separation.py` | En `applications.json` los estados de ventana (`open`, `active`, `maximized`, `focused`) son booleanos independientes de los del dominio. | Datos reales |
| `capture/screen/test_application_state_unknown.py` | Un estado desconocido nunca se trata como abierto. | Unitario |
| `capture/screen/test_state_comparison.py` | Comparacion y reconciliacion entre estado declarado y observado (`screen.py`). | Unitario + datos reales |
| `tests/core/ui_element_model/test_ui_element_behavior.py` | `UIElement`, `UIElementData` (calibrado, geometria, nombres, serializacion) y su uso en `ApplicationKnowledge` y el planificador. | Unitario/integracion; lee datos reales |
| `tests/core/ui_element_model/test_ui_element_type_description.py` | Tipo y descripcion de los elementos en todas las capas. | Comprueba el comportamiento actual, que pierde la descripcion: fallara cuando se corrija ese defecto |
| `tests/core/ui_element_model/test_ui_elements_structure.py` | Estructura real de `ui_elements` en `applications.json` y su reconstruccion. | Datos reales |
| `tests/core/ui_element_model/test_ui_elements_format_conversion.py` | `ui_elements_from_any` con cada formato que convive (diccionario por nombre de `applications.json` y de `ui_knowledge`, lista de entidades, lista de `UIElement`), sin perder campos ni tocar el origen; y que `_reconstruct_ui_elements` avisa de lo que rechaza. | Unitario; lee `data/knowledge/applications.json` (escrito sin ejecutar) |
| `tests/hands/calibration/coordinate_manager/test_ui_knowledge_coordinate_separation.py` | En el formato oficial de `macros_coords.json`, el conocimiento UI va sin coordenadas y las coordenadas van en `calibraciones`; `CoordinateManager` fusiona ambas secciones, usa `legacy_data.macros` como respaldo y arranca sin error si el fichero no existe (sin crearlo). | Unitario sobre el fixture `tests/hands/calibration/fixtures/macros_coords_formato_oficial.json`; no lee `data/`; desactiva el logging durante todo el modulo |
| `test_paquete_eyes.py` | Lo que exporta el paquete `src.eyes`. | Unitario |

`tests/eyes/fixtures/` contiene el informe JSON que genera la prueba de fusion, su log y los ficheros de bloqueo GUI.

## 10. `tests/memory` y `tests/helpers`

Todos trabajan sobre un `MemoryManager` en carpeta temporal; nunca tocan `data/memory/entities.json`.

| Fichero | Que prueba |
|---|---|
| `memory/test_entity_resolver.py` | `EntityResolver` consulta primero el catalogo global de aplicaciones, despues la memoria de dominio y, si no hay nada, crea una entidad temporal. |
| `memory/test_entity_resolver_runtime.py` | Resolucion por nombre, alias y mencion dentro de la frase; tipo incompatible; referencia vacia; registro con campos nulos; dos candidatas sin evidencia (ambigua, sin escribir nada); desempate por reciente, historial y preferencias; aprendizaje solo con resultado observado (tres aciertos lo activan, un fallo lo retira, persiste al reiniciar) sin tocar `entities.json`; resolucion en lote. Escrito sin ejecutar. |
| `memory/test_entity_url_resolution.py` | `valid_http_url` (http/https con dominio y sin espacios, texto de 100.000 caracteres sin tardar), `resolve_entity_to_url` (no fabrica URL), `verify_entity_integrity` y `resolve_url` (una URL desconocida no se atribuye a otra entidad). Escrito sin ejecutar. |
| `memory/test_memoria_conversacion_y_prediccion.py` | Equipo limpio: `ConversationMemory` no crea carpetas con nombre de fichero y guarda el historial en `data/`; la memoria predictiva guarda su fichero sin temporales, lo recupera al reiniciar, quita una carpeta vacia con su nombre y no pasa de 1 en la tasa de exito; ventanas por un adaptador de escritorio simulado; `DomainMemory.get_entity`. Escrito sin ejecutar. |
| `memory/storage/test_memory_user_preferences.py` | Preferencias: guardar, actualizar, recuperar tras reiniciar, aislamiento entre usuarios de nombre parecido, fallo de escritura sin temporales ni cache falsa, copia del fichero corrupto antes de escribir, y un fallo observado no cuenta como uso. Escrito sin ejecutar. |
| `memory/storage/test_memory_storage_contrato.py` | `JSONStorage` con ruta de fichero inexistente; `clear_memory` no vacia el catalogo; un registro de ejecucion por llamada; atributos por entidad; lo leido no comparte datos con la cache; registros con campos nulos; estado del mundo ilegible. Escrito sin ejecutar. |
| `memory/storage/test_memory_entities_json_estado_inicial.py` | `save_entity` acepta un `entities.json` ausente o vacio; con uno corrupto, no-lista o cortado guarda una copia exacta del original, conserva las entidades completas y anade la nueva; si la copia falla, no toca el fichero. |
| `memory/storage/test_memory_persistencia_admitida_catalogo.py` | Las entidades se guardan de verdad en disco, sobreviven a un reinicio del gestor y se actualizan sin duplicar. |
| `memory/test_conversation_aliases_historial.py` | Aliases (carga, normalizacion, nunca devuelve objetivos, `save_alias` persistente) e historial (sin duplicados, recorte, limpieza de ficheros antiguos duplicados). |
| `memory/storage/test_memory_save_entity_persist_bug.py` | Regresion de un fallo antiguo de persistencia (su docstring dice que debe fallar, pero el fallo ya esta corregido). |
| `helpers/entities_state.py` | Utilidad: copia `entities.json` a una carpeta temporal, opera sobre la copia y demuestra con SHA-256 que el original no cambio (`verify_entities_json_unchanged`). |
| `helpers/ollama_session.py` | Utilidad: servidor Ollama compartido por la sesion de pytest (`servidor_ollama_de_sesion()` lo arranca la primera vez o reutiliza el que ya responde; `cerrar_servidor_ollama_de_sesion()` cierra solo el arrancado por la sesion). La usan la fixture `ollama_server` y los tests GUI con Qwen3-VL. Si Ollama no esta instalado lanza `OllamaServerError` y el test falla. |
| `helpers/test_entities_state_helper.py` | Tests de esa utilidad. |

## 11. `tests/hands`

La carpeta mas grande. Esta agrupada por area.

### 11.1 Descubrimiento de aplicaciones (`apps/`)

| Fichero | Que prueba | Tipo |
|---|---|---|
| `test_application_discovery.py` | `ApplicationDiscovery`, clasificador y preflight: fuentes, candidatos, registro en SQLite temporal. Incluye la busqueda por nombre filtrada antes de los limites de cada fuente (control negativo sin filtro), el filtro `name_contains` en la consulta al inventario, el descarte de rutas `\Windows\WinSxS\` y la semantica de PATH (solo cuenta la primera carpeta). | Integracion (se salta si falta `notepad.exe`) |
| `test_platform_launch_service.py` | `ApplicationLaunchService` y `ApplicationLaunchAdapter.verify` con dobles solo en la frontera del SO: ventana nueva de un proceso que ya existia (y control negativo sin ventana nueva o sin instantanea previa), procesos preexistentes nunca propios, apertura recordada invalidada al cerrarse la ventana, comando del catalogo fuera de PATH lanzado por la ruta del preflight y deteccion de proceso residente sin ventana. | Unitario |
| `test_launch_windows_desempate.py` | `preferir_destino_de_la_misma_aplicacion` y `WindowsLaunchAdapter._from_resolution` (multiplataforma, rutas de Windows con `ntpath`): paquete frente a stub de System32 o alias de WindowsApps (elige el AUMID), ruta de PATH en mayusculas y `%windir%` sin expandir, System32 frente a copia en WindowsApps del mismo fichero (elige System32), y controles negativos que deben quedar ambiguos (Store frente a escritorio, dos paquetes, dos `.exe` distintos aunque difiera la confianza, copia con otro nombre) | Unitario |
| `test_aplicaciones_integradas_windows.py` | Windows en otro idioma (multiplataforma, fuentes del SO con la forma real de Get-StartApps): variantes de `aplicaciones_integradas_windows` (mismo resultado en espanol, ingles o `.exe`; sin tildes; sin coincidencias parciales; sin variantes para terceros ni herramientas de riesgo), `buscar_por_nombre` ("calculadora" en un menu en ingles, "calculator"/"notepad" en uno en espanol, "explorador de archivos" no trae Internet Explorer), verificacion de ventana por AUMID con titulo distinto del nombre (y controles: ventana preexistente, otro AUMID, AUMID ilegible) y filtro de herramientas de riesgo con nombres en ingles | Unitario |
| `test_platform_launch_entorno_real.py` | Ciclo real con `ApplicationLaunchService` (abrir, no repetir la apertura, cerrar solo lo propio, VS Code sin cambios), una aplicacion por vez: `test_01` Bloc de notas (`exe`/`command` en Windows 10; en Windows 11 se admite solo el AUMID `Microsoft.WindowsNotepad_8wekyb3d8bbwe!`), `test_02` Calculadora por AUMID y `test_03` Calculadora pedida en ingles y en espanol (mismo paquete `Microsoft.WindowsCalculator_8wekyb3d8bbwe` sea cual sea el idioma de Windows). Requiere `JARVIS_TEST_GUI_REAL=1` | Entorno real (Windows) |
| `test_application_discovery_sources.py` | Fuentes de Windows (menu Inicio, PATH, App Paths, ventanas abiertas). | Sistema real, Windows |
| `test_application_discovery_no_recursive_disk_search.py` | El descubrimiento no recorre el disco de forma recursiva por defecto. | Unitario |
| `test_discovery_source_report.py`, `test_discovery_source_report_3816.py` | `CalibrationManager.get_discovery_source_report`. | Unitario |
| `test_descubrimiento_fuentes_existentes_entorno_real.py` | Descubrimiento real + clasificacion + validacion del destino (inventario temporal). No lanza nada. | Sistema real, Windows |
| `test_candidatos_reales_entorno_real.py` | Cadena real descubrir -> clasificar -> preflight. No lanza nada. | Sistema real |
| `test_clasificacion_candidatos_lanzamiento_entorno_real.py` | Clasificador y preflight con `notepad`, `cmd`, `ping`, `kernel32.dll` reales. | Sistema real, Windows |
| `test_clasificacion_tipos_lanzamiento_entorno_real.py` | Tipos de lanzamiento con la base real de inventario (solo lectura). | Sistema real |
| `test_application_launch_classifier.py` | `ApplicationLaunchClassifier`. | Unitario (parte solo Windows) |

### 11.2 Inventario del sistema (`inventory/`)

| Fichero | Que prueba | Tipo |
|---|---|---|
| `test_system_inventory_storage.py` | Contrato completo de `SystemInventoryStorage`: esquema, retencion, caducidad, bloqueos de escaneo, busqueda y paginacion (incluida la subcadena `name_contains` filtrada antes del LIMIT y con comodines LIKE escapados), privacidad. | Integracion (SQLite temporal) |
| `test_verificacion_integridad_al_abrir.py` | `verify_integrity_al_abrir`: base pequena -> verificacion completa; base grande (umbral parcheado a 0) -> `quick_check(tabla)` de cada tabla salvo `file_entries` sin llamar a la completa; `JARVIS_INVENTARIO_VERIFICACION_COMPLETA=1` fuerza la completa; `initialize` usa la verificacion al abrir; un fichero que no es SQLite falla | Unitario (SQLite real en temporal) |
| `test_system_inventory.py` | Primer inventario, control de recorrido, medicion de recursos, politica de refresco. Deteccion de junctions/enlaces de Windows por reparse point (sinteticos), `conservar_entradas`, escaner que no aborta por una ruta repetida y que cierra el `scan_run` como `error` ante una excepcion. Con junction NTFS real (`mklink /J`), solo en Windows: una junction hermana no oculta el directorio real. | Integracion |
| `test_filesystem_observer.py` | Observador opcional de cambios (`watchdog`). El caso "sin watchdog" carga el modulo con el import de `watchdog` bloqueado, asi que no depende de que este instalado. | Unitario |
| `test_process_tree.py` | Los procesos abiertos se reconocen aunque `tasklist` conteste en espanol (cp850, con tildes) y Python lea en UTF-8. | Unitario |
| `test_buscar_candidatos_para_orden_entorno_real.py` | `buscar_candidatos_para_orden`. | Integracion real (unidad `C:`) |
| `test_inventario_volumen_significativo_entorno_real.py` | Busqueda, paginacion y rendimiento con miles de ficheros temporales. | Integracion real |
| `test_diferenciacion_estado_acceso_entorno_real.py` | Diferenciar estados de acceso de ficheros reales. | Integracion, Windows |
| `test_revalidar_destino_aplicacion_entorno_real.py` | Revalidar el destino de una aplicacion. | Integracion |
| `test_volumes_montados_entorno_real.py` | Solo se consultan volumenes montados. | Integracion, Windows |
| `test_inventario_integridad_privacidad_almacenamiento_entorno_real.py` | Integridad, privacidad y almacenamiento. | Integracion |
| `test_inventario_no_altera_entidades_entorno_real.py` | Escanear no modifica las entidades. | Integracion |
| `test_inventario_no_alteracion_ejecucion_completa_entorno_real.py` | SHA-256 antes/despues de ficheros de muestra y de los JSON reales del proyecto. | Sistema real (solo lectura) |
| `test_inventario_oculto_unicode_largo_permisos_entorno_real.py` | Ficheros ocultos, Unicode, rutas largas y acceso denegado. | Integracion, Windows |
| `test_inventario_vs_sistema_archivos_entorno_real.py` | El inventario coincide con el sistema de ficheros. | Integracion |
| `test_persistencia_recuperacion_inventario_entorno_real.py` | Persistencia, reapertura, migracion de esquema, base corrupta o ausente. | Integracion |
| `test_escaneo_volumenes_locales_completo_entorno_real.py` | Escaneo completo de todos los volumenes locales fijos disponibles (o los indicados con `--volumen`; `--raiz` para un subarbol y `--db-path` para otra base). Comprueba `scan_run` correcto, entradas persistidas iguales a las procesadas y que cada carpeta de primer nivel listable por el SO tiene entradas; informa entradas por carpeta y errores por categoria. | **Manual y prohibido por las reglas** (ver seccion 13) |

### 11.3 Preflight (`apps/`)

| Fichero | Que prueba | Tipo |
|---|---|---|
| `test_application_preflight.py` | `ApplicationPreflight`: comprobaciones, bloqueos, elevacion. | Unitario |
| `test_application_preflight_availability.py` | Disponibilidad. | Unitario |
| `test_application_preflight_launch_destination.py` | `validate_launch_destination`. | Unitario |
| `test_application_preflight_resolve_executable.py` | Estrategias de `resolve_executable`. | Unitario |
| `test_preflight_gatekeeper_entorno_real.py` | Rechaza destinos desconocidos, ambiguos o manipulados y acepta los reales. No lanza nada. | Sistema real |
| `test_matriz_sistemas_operativos_adaptadores_entorno_real.py` | Deteccion del SO y adaptador Windows para `.exe`, `.lnk`, `ms-settings:`, `https:`. | Sistema real; espera Windows |

### 11.4 Catalogo de aplicaciones y entidades (`apps/`)

| Fichero | Que prueba | Tipo |
|---|---|---|
| `test_application_entities_auto_registration.py` | Auto-registro (upsert) de aplicaciones descubiertas y preservacion de las existentes. | Integracion |
| `test_application_entities_machine_resolution.py` | Catalogo global frente a inventario local por `machine_id`. | Integracion |
| `test_application_entities_equipo_nuevo.py` | Dos `machine_id` aislados (equipo nuevo). | Integracion |
| `test_application_entities_sqlite_registro_real.py` | Lectura de la base real; comprueba que no cambia (SHA-256). | Sistema real (solo lectura) |
| `test_registrar_aplicaciones_desde_inventario_entorno_real.py` | Registra como candidatos los `.exe` del inventario real, leido sin tocarlo, en una base temporal. | Entorno real |
| `test_registro_candidato_autorizado_entorno_real.py` | Registro de un candidato autorizado. | Sistema real (escritura en base temporal) |
| `test_disponibilidad_vs_autorizacion.py` | "Disponible" no significa "autorizado". | Unitario |
| `test_duplicados_y_preservacion_entities_json.py`, `test_entities_json_preservation_discovery.py` | No hay duplicados y `entities.json` se conserva. | Integracion / unitario |

### 11.5 Modelo y contrato de aplicaciones (`apps/`)

Todos unitarios o de integracion con memoria temporal:

- **Contrato y datos:** `test_application_identification.py`, `test_application_mandatory_data.py`, `test_application_optional_data.py`, `test_application_minimal_contract.py`, `test_application_contract_no_duplication.py` (lee `applications.json` real), `test_application_data_format.py`, `test_application_data_incomplete.py`, `test_application_invalid_json.py`, `test_application_source_missing.py`.
- **Carga y registro:** `test_application_load.py`, `test_application_load_correctness.py`, `test_application_read.py`, `test_application_register_duplicates.py`, `test_application_register_in_memory.py`.
- **Resolucion por nombre:** `test_application_name_resolution.py`, `test_application_alias_resolution.py`, `test_application_resolution_evidence.py`, `test_application_resolution_ambiguity.py`.
- **Clasificacion y conocimiento dinamico:** `test_application_classification.py` (instalada/en ejecucion/disponible), `test_application_discovered_temporary.py`, `test_application_discovery_persistence_contract.py`, `test_application_discovery_separation.py` (observado frente a inferido).
- **Capacidades:** `test_capability_absent_verification.py`, `test_capability_availability_distinction.py`, `test_capability_query_contract.py`.
- **Consumidores:** `test_application_consumers_real_model.py` y `test_consumer_api_compatibility.py` (casi duplicados): el modelo real usado por Executor, Planner, HTN y Brain.
- **Gestor de aplicaciones:** `test_applications_core.py`; `applications_core/test_primitivas_ventana.py` (cierre ordenado sin matar el proceso si queda una ventana, espera por estado real, activar, mover y maximizar por el contrato fuera de Windows) y `applications_core/test_navegacion_url.py` (`navigate_to_url` registrada y solo http/https con dominio). Unitarios (escritos sin ejecutar).

### 11.6 Lanzamiento, proceso y ventana (`launch/`)

Cada comportamiento tiene una version unitaria (con mocks) y una real (`*_entorno_real.py`) que abre Mapa de caracteres (`C:\Windows\System32\charmap.exe`), verifica y cierra solo su propio proceso. Si Mapa de caracteres ya estaba abierto, lo reutiliza y no lo cierra.

| Comportamiento | Unitario | Real (Windows, abre apps) |
|---|---|---|
| Proceso tras lanzar | `test_verificacion_proceso_despues_lanzamiento.py` | `test_verificacion_proceso_despues_lanzamiento_entorno_real.py` |
| Ventana del proceso | `test_detectar_ventana_por_proceso.py` | `test_detectar_ventana_por_proceso_entorno_real.py` |
| Espera con timeout | `test_espera_ventana_timeout.py` | `test_espera_ventana_timeout_entorno_real.py` |
| Ventana visible | `test_verificar_ventana_visible_aplicacion.py` | `test_verificar_ventana_visible_aplicacion_entorno_real.py` |
| Estabilidad minima | `test_estabilidad_minima_proceso_ventana.py` | - |
| Estados de lanzamiento | `test_estados_lanzamiento_aplicacion.py` | `test_estados_lanzamiento_aplicacion_entorno_real.py` |

Otros:

- `test_apertura_aplicacion_cerrada_entorno_real.py`: abrir una aplicacion cerrada, incluida una ruta inexistente.
- `test_casos_edge_lanzamiento_entorno_real.py`: ya abierta, ruta obsoleta, timeout, el proceso termina, sin ventana, nombre que pediria elevacion.
- `test_ciclo_completo_apertura_cerrar_entorno_real.py`: ciclo completo en un solo test.
- `test_ciclo_vida_gui_entorno_real.py`: ciclo de vida con la clase base de `test_base_ciclo_vida_gui.py` (utilidad; no tiene tests propios).
- `test_apertura_aplicaciones_inocuas_entorno_real.py`: ciclo real de Bloc de notas y Calculadora (falla, no se salta, si ya tenian una ventana abierta: no puede probar una instancia propia); de Edge solo comprueba que existe y pasa el preflight, porque reutiliza procesos residentes y su cierre por PID no seria seguro.
- `test_aplicacion_ya_abierta_entorno_real.py`: detecta una instancia ya abierta sin tocar la del usuario.
- `test_lanzamiento_discord_entorno_real.py`: Discord real.
- `test_restore_window_state.py`: restaurar el estado de una ventana (necesita `pywin32`; solo Windows).
- `apps/windows/test_window_verification.py`: verificacion de aplicacion abierta.

### 11.7 Calibracion (`calibration/`)

| Fichero | Que prueba | Tipo |
|---|---|---|
| `test_calibration_manager.py` | `CalibrationManager` (lanzamiento simulado). | Unitario |
| `test_dynamic_ui_presence.py` | `evaluate_presence` y `ElementPresence` de `src.hands.calibration.dynamic_ui`: distingue presente en el arbol, visible, habilitado e interactuable ahora de un nodo de accesibilidad (ventana en primer plano, caja dentro del monitor y de la ventana, accion disponible). | Unitario, determinista, sin SO ni GUI. |
| `test_dynamic_ui.py` | `classify_dynamic_element`, `is_transient`, `can_assign_coordinates`, `navigation_for_element`, `semantic_reference`, `frame_is_fresh`, `UIChangeDetector` y `ElementRelocator` de `src.hands.calibration.dynamic_ui`: menus, popups, tooltips, pestanas, dialogos, listas virtualizadas, scroll, hover y carga asincrona; nunca asigna coordenadas a controles no renderizados. | Unitario, determinista, sin SO ni GUI. |
| `test_dynamic_ui_relocation.py` | `ElementRelocator.relocate`, `navigation_for_element`, `frame_is_fresh`, `UIChangeDetector` y `can_assign_coordinates` de `src.hands.calibration.dynamic_ui`: relocalizacion por identidad sin coordenadas, popup y transitorio sin coordenadas persistentes, control desaparecido, ventana no en primer plano y limite de antiguedad de frame entre deteccion y accion. | Unitario, determinista, sin SO ni GUI. |
| `test_calibrate_application_universal.py` | `calibrate_application` y `calibrate_application_deep` universales: sin codigo por programa, delegan en el `UICalibrationPipeline` unico (argumentos de la llamada) y convierten su `CalibrationReport` en `CalibrationResult` (exito, monitor, elementos, fallos por etapa, excepcion). Con el pipeline real y adaptador/lanzador vigilados, la etapa preflight rechaza aplicaciones bloqueadas o con riesgo de elevacion sin tocar el SO. La profundidad bajo demanda (`calibrate_application_deep`) explora completa (`depth="deep"`) o solo la rama del Planner (`depth="branch"`). | Unitario |
| `test_calibration_requirements.py` | Requisitos de calibracion y su uso en el planificador. | Unitario |
| `test_calibracion_descubrimiento_requisitos.py` | Del descubrimiento a los requisitos de calibracion. | Unitario |
| `calibrator/test_calibrator.py` | `EnhancedCalibrator` con una estrategia doble: elemento inexistente, ya calibrado (no se vuelve a calibrar), politica `NEVER`, `ASK` sin permiso, estrategia que falla y calibracion correcta con sus coordenadas. | Unitario, multiplataforma (escrito sin ejecutar) |
| `coordinate_manager/test_macros_coords_schema_migration.py` | Formato de `macros_coords.json`: `validate_macros_coords` (formato oficial sin problemas, raiz que no es un objeto, elemento sin `type`, pantallas y coordenadas mal escritas, secciones y campos desconocidos) y carga del gestor (JSON cortado, lectura sin reescritura, lo valido se carga aunque algo falle, `[x, y, ancho, alto]` da punto y region, seccion `macros` del calibrador manual). | Unitario (escrito sin ejecutar) |
| `coordinate_manager/test_resource_keys_and_audit.py` | Claves de recursos (la misma con cualquier forma de nombrar la aplicacion, la exacta gana), `element_status` (calibrado, conocido, desconocido) y `audit_legacy_calibrations` (monitor que no existe, punto fuera de su monitor, conocido sin coordenadas, coordenadas de algo desconocido, sin cambios en los recursos). | Unitario (escrito sin ejecutar) |
| `coordinate_manager/test_coordinate_resolution.py` | `CoordinateManager.get_resource_coordinates`: con una pantalla pedida solo vale el punto de esa pantalla, sin pantalla el monitor activo, recurso no usable; `save_calibration` sin `x`/`y` no registra nada. | Unitario (escrito sin ejecutar) |
| `calibration_manager/test_consolas_y_descubrimiento_macos.py` | Filtro de calibracion: una consola se descubre pero no se calibra; descubrimiento de aplicaciones en macOS desde los bundles `.app` con el limite del sistema doblado (repetidas, herramientas sensibles, VS Code); en macOS no se lanza PowerShell; `calibrate_all_applications` sin aplicaciones dice por que. | Unitario, multiplataforma (escrito sin ejecutar) |
| `calibration_manager/test_clave_de_almacenamiento.py` | Clave con la que se guarda cada calibracion: los nombres de una misma aplicacion dan la misma y "Notepad++", "Paint.NET" o "Knowledge Base" no usan la de otra. | Unitario, multiplataforma (escrito sin ejecutar) |
| `calibration_pipeline/test_exploracion_a_fondo.py` | Lo que decide el pipeline alrededor de la exploracion: que mapa se queda guardado si se corta, que ventana acepta al reiniciar la aplicacion, que pestana cierra en el navegador del usuario y cuando mira la captura. | Unitario, multiplataforma (escrito sin ejecutar) |
| `calibration_pipeline/test_limpieza_y_primer_plano.py` | Limpieza del pipeline con un adaptador doble: la ventana que abrio JARVIS se cierra, la reutilizada vuelve a su sitio sin cerrarse y el primer plano vuelve a la ventana anterior (aviso si ya no existe o no se deja activar). | Unitario, multiplataforma (escrito sin ejecutar) |
| `test_coordinate_spaces.py` | Espacios de coordenadas formales (FRAME_PIXELS, MONITOR_PIXELS, DESKTOP_PIXELS, DESKTOP_POINTS, WINDOW_RECT, WINDOW_CLIENT, CLIENT_NORMALIZED), transformaciones entre espacios, punto seguro dentro de un control y redondeo de entrada; geometria sintetica de Windows y macOS, sin SO ni GUI. | Unitario |
| `test_transformaciones_coordenadas_entorno_real.py` | Transformaciones entre espacios de coordenadas con captura real de una region del monitor, ventana real de Notepad y lectura del puntero en Windows real: recorte de region, rectangulo visible (borde/sombra DWM), escritorio <-> ventana <-> zona cliente <-> normalizado 0..1 y redondeo de entrada. | GUI real, Windows; requiere `JARVIS_TEST_GUI_REAL=1`; abre y cierra una sola aplicacion propia. |
| `test_mouse_coordinate_transform_entorno_real.py` | Mide el error de transformacion de coordenadas hasta el espacio de entrada del raton (`PointerVerifier` + `CoordinateTransformer`) en pixeles y relativo al tamano del area cliente, para cada monitor y escala reales del equipo, sobre una instancia propia de Notepad por monitor. | GUI real, Windows; requiere `JARVIS_TEST_GUI_REAL=1`; abre y cierra una sola aplicacion propia. |
| `test_calibration_profile_storage.py` | Almacen SQLite de perfiles de calibracion UI (tablas calibration_profiles y calibration_controls): estados separados semantico/geometrico/accion, puertas de calidad por control y perfil, transaccion atomica con rollback ante interrupcion, aislamiento por machine_id, bloqueo por base de otro equipo o corrupta, reinicio conservando perfiles, marca de tiempo calibrated_at, persistencia solo de lo que pasa la puerta de calidad, migracion v5 a v6 versionada y transaccional, y verificacion de que entities.json no guarda datos fisicos ni coordenadas. | Unitario + integracion SQLite temporal real |
| `test_calibration_profile_validity.py` | Evaluacion de vigencia de perfiles de calibracion: al cargar un perfil se exige coincidencia de machine_id, plataforma, monitor, escala/DPI, resolucion, orientacion y estado de ventana; perfiles de otro equipo o topologia no equivalente se rechazan; datos incompletos marcan obsoleto y exigen recalibracion; ventana minimizada u oculta se rechaza para la accion actual. | Unitario, determinista, sin GUI ni SO real. |
| `test_calibration_recompute_relocalizar.py` | Recalculo de coordenadas absolutas y relocalizacion de controles al cambiar de monitor con igual escala (recompute sin recalibrar), invalidacion por cambio de escala y por version de detector, carga de perfil vigente con cache absoluta y recursos para el planificador. | Unitario, determinista, sin GUI ni SO real. |
| `test_calibration_planner_integration.py` | Integracion entre ApplicationManager y CoordinateManager para el Planificador: get_planner_resources publica solo recursos vigentes para la ventana y monitor actuales (filtrados por machine_id, huella y vigencia); calibration_required devuelve solo si hace falta calibrar; publish_validated_resources publica UIResources desde perfiles vigentes y retira recursos legacy de la misma aplicacion; ApplicationManager.get_calibration_status expone solo {application, registered, calibration_required}, nunca coordenadas ni geometria. | Unitario, determinista, sin GUI ni SO real. |
| `test_recompute_absoluto_monitor_entorno_real.py` | Recalculo de absolutas con ventana real de Notepad movida al monitor no principal mas a la derecha: el punto recalculado desde la geometria relativa cae dentro del area cliente real del monitor destino. | GUI real, Windows; requiere `JARVIS_TEST_GUI_REAL=1`; abre y cierra una sola aplicacion propia. |
| `test_calibration_invalidation.py` | Reglas de inactivacion y recalculo de perfiles de calibracion: cambio de monitor con igual escala -> recompute; cambio de escala/DPI, resolucion u orientacion en el mismo monitor -> recalibrate; cambio de tamano del area cliente -> recalibrate; cambio de posicion de ventana (mismo tamano) -> recompute; ventana minimizada u oculta -> reject; otro machine_id o SO -> reject; sin perfil -> recalibrate; desconexion de monitores o ventana no encontrada -> entorno no disponible (reject); salida de captura (ventana desaparece entre llamadas) -> entorno no disponible; version de detector distinta -> invalida solo los controles afectados. Incluye tests sinteticos deterministas (sin GUI ni SO real) y un test GUI real opcional con Notepad en el monitor de pruebas. | Unitario + GUI real opcional; requiere `JARVIS_TEST_GUI_REAL=1` para la parte real |
| `test_gui_calibration_fixture_entorno_real.py` | Prueba GUI real de la fixture de calibracion `tests/fixtures/gui_calibration_app/`: lanza la ventana, la situa en el monitor no principal mas a la derecha y la maximiza, verifica que el arbol UI Automation expone los 16 controles con su identificador estable, que el control dibujado a mano `canvas_mano` no expone nombre semantico (sin accesibilidad) y que hacer clic en `btn_aceptar` incrementa su contador en el canal separado `runtime/action_counts.json`. | GUI real, Windows; requiere `JARVIS_TEST_GUI_REAL=1`; abre y cierra solo la instancia propia de la fixture, sin tocar Visual Studio Code ni la configuracion de monitores. |
| `test_fixture_unit.py` (en `tests/fixtures/gui_calibration_app/`) | Construye la ventana de la fixture con Qt en modo offscreen y verifica los 16 controles: identificador estable (objectName/accessibleName), geometria de referencia exacta y acciones inocuas instrumentadas que solo incrementan un contador de memoria sin efectos secundarios. | Unitario, offscreen (Qt), sin GUI ni SO real. |
| `test_chat_fixture_unit.py` (en `tests/fixtures/gui_chat_app/`) | App de chat de prueba con Qt offscreen y clics reales de QTest: seleccionar Manolito abre su chat, escribir "hola" y Enviar lo anade al historial y al registro de eventos (`JARVIS_CHAT_FIXTURE_EVENTOS`); Ajustes, pestanas y "Borrar historial" registran su evento; enviar vacio no registra mensaje. | Unitario, offscreen (Qt), sin GUI ni SO real. |
| `test_ground_truth_canal_separado_entorno_real.py` | Verifica que la fixture expone su verdad-terreno en runtime/truth_ground.json (geometria de referencia de cada control) como canal separado y que el detector evaluado (UI Automation + VisualUIDetectorFusion) detecta los controles solo a partir del arbol de accesibilidad de la ventana, sin leer runtime/truth_ground.json. Parte offscreen de estructura de la verdad-terreno; parte GUI real lanza la fixture en el monitor no principal mas a la derecha, la maximiza, compara los controles detectados contra la verdad-terreno leida por la prueba y bloquea la lectura del canal durante la fusion para demostrar que el detector no lo consume. | Unitario (offscreen) + GUI real, Windows; requiere `JARVIS_TEST_GUI_REAL=1`; abre y cierra solo su propia instancia de la fixture. |
| `test_deep_ui_exploration.py` | Prueba GUI real de la exploracion profunda y segura de la UI sobre la fixture de calibracion: lanza la fixture, la situa en el monitor no principal mas a la derecha y la maximiza, ejecuta DeepUIExplorer.explore() y comprueba que construye el mapa de estados UI, que no ejecuta acciones prohibidas (el boton Borrar nunca se pulsa y ninguna accion de escritura/efecto se realiza), que verifica la vuelta al estado anterior tras cada accion y que respeta los limites de presupuesto. | GUI real, Windows; requiere `JARVIS_TEST_GUI_REAL=1`; abre y cierra solo la instancia propia de la fixture. |
| `test_calibracion_aplicaciones_entorno_real.py` | Calibracion real por `UICalibrationPipeline` (politica de pruebas) de Bloc de notas, Calculadora (UWP, `calculadora` o `calculator`) y un navegador Chromium (`chrome`; falla si Chrome tiene ventanas del usuario), una aplicacion por test. Para cada una: exito sin etapa fallida, instancia propia (no reutiliza ventanas del usuario), perfil persistido, al menos un control validado, monitor no principal mas a la derecha, ventana propia cerrada al terminar y ventanas de VS Code sin cambios. No escribe texto ni pulsa controles.. Con `-s` imprime para cada aplicacion tiempos por etapa, candidatos por fuente, datos de Qwen3-VL, puerta de calidad, puntero y foco restaurado; si falla, el mensaje los incluye | GUI real, Windows; requiere `JARVIS_TEST_GUI_REAL=1`; lock de fichero; falla (no se salta) si la aplicacion ya tiene ventanas del usuario. |
| `test_qwen_robustez.py` | Qwen3-VL en el pipeline: JSON cortado conserva los elementos completos; copia reducida (lado mayor 1600) enviada y borrada, cajas en pixeles de la captura original; espera maxima y `num_predict` pasados a la vision (y llamada sin ellos si la vision no los admite); error de Ollama como aviso; `vision.py` sin `timeout` llamada unica y con `timeout` streaming que corta la conexion y devuelve lo recibido (`done_reason=timeout`); lo mismo en `vision_only.py` | Unitario (Ollama sustituido en la frontera) |
| `test_contenido_alojado.py` | `_wait_hosted_content` con un adaptador sintetico: una ventana de `applicationframehost.exe` espera hasta tener controles accionables (pantalla de carga de las apps empaquetadas), otras ventanas no esperan y sin contenido agota el limite y deja un aviso. | Unitario, multiplataforma |
| `test_control_id_unico.py` | `_unique_control_ids`: ids repetidos (textos de OCR "0", "x", sin nombre; caso real de la Calculadora en Windows) reciben `#1`, `#2`... en orden de lectura; un id unico (o de accesibilidad) no cambia; el sufijo no choca con otro id; el resultado no depende del orden de entrada | Unitario |
| `test_navegacion_verificada.py` | Exploracion en modo clic sobre una app de chat simulada que responde a clics en coordenadas (`tests/fixtures/simulated_chat_desktop.py`): estados con profundidad y camino desde la raiz (Ajustes -> Avisos), evidencia de clic real en cada transicion, bucles sin efecto marcados, vuelta por reinicio tras abrir un chat, "Borrar historial" nunca pulsado, JSON con coordenadas, reproduccion de todos los caminos con coordenadas guardadas (tambien con la ventana movida), coordenada guardada corrompida (a otro contacto o a zona vacia) detectada ANTES del clic sin abrir ningun chat, coordenadas en vivo: un contacto nuevo arriba desplaza la lista y el navegador llega igualmente a Manolito (con coordenadas guardadas no pulsa), elemento no localizable de forma unica (caja guardada y estado verificado despues), raiz distinta tras reiniciar sin ningun clic, busqueda en el mapa sin tildes ni mayusculas, "mandar hola a Manolito" confirmado por el registro de la app, escribir sin permiso rechazado, opciones de desplegable y elementos fuera del contenedor de navegacion no se pulsan | Unitario |
| `test_navegacion_chat_entorno_real.py` | Lo mismo en Windows real sobre `tests/fixtures/gui_chat_app` (PySide6) en el monitor de pruebas: exploracion con clics reales, JSON en `tests/fixtures/_tmp_ui_maps/`, todos los caminos reproducidos, "mandar hola a Manolito" verificado en el registro de eventos de la app y en el historial, coordenada guardada corrompida detectada antes del clic y, con coordenadas en vivo, el chat de Manolito alcanzado igualmente (confirmado por el registro de la app). Requiere `JARVIS_TEST_GUI_REAL=1` | Entorno real (Windows) |
| `test_navegacion_ajustes_entorno_real.py` | "Abre Ajustes y navega": `UICalibrationPipeline.calibrate("configuracion", depth="deep")` con `explore_navigation=True` (solo panel de navegacion, profundidad 1): calibracion, mapa JSON, solo clics verificados de navegacion, caminos reproducidos con coordenadas guardadas. Requiere `JARVIS_TEST_GUI_REAL=1` | Entorno real (Windows) |
| `ui_exploration/test_exploracion_niveles.py` | Niveles `segura`/`navegacion`/`amplia` sobre un escritorio de paneles simulado: que se pulsa en cada nivel, terminos prohibidos, controles de valor y de la barra de titulo nunca, vuelta por el boton atras. | Unitario, multiplataforma (escrito sin ejecutar) |
| `ui_exploration/test_exploracion_macos.py` | La misma exploracion sobre el escritorio macOS simulado (roles AX: pestanas `AXRadioButton`, filas `AXRow` seleccionables, ventana de tamano fijo). | Unitario, multiplataforma (escrito sin ejecutar) |
| `ui_exploration/test_resolvedor_en_vivo.py` | `LiveElementResolver`: elemento a la vista, desplazado, en otro estado del mapa, nuevo, borrado y repetido (pregunta); buscador solo con permiso. | Unitario, multiplataforma (escrito sin ejecutar) |
| `ui_exploration/test_exploracion_visual.py` | `VisualTreeAdapter` sobre un lienzo simulado sin accesibilidad: candidatos por imagen, clic verificado, efecto por diferencia de captura, etiquetas prohibidas. | Unitario, multiplataforma (escrito sin ejecutar) |
| `ui_exploration/test_vigencia_mapa.py` | `assess_map_validity`, `refresh_coordinates`, `refresh_map`, `revalidate_paths` y la invalidacion de tramos en `go_to`. | Unitario, multiplataforma (escrito sin ejecutar) |
| `ui_exploration/test_acciones_mapa.py` | `MapInteraction.activate` sobre el chat simulado: pulsa lo que esta a la vista, navega por el mapa, no pulsa "Enviar", pregunta ante repetidos, clic sin efecto, sin mapa, mapa ilegible (cuenta como no tenerlo), mapa de otra version, aplicacion que no abre; `CalibrationManager.activate_application_element` y la accion `activar_elemento_aplicacion`. | Unitario, multiplataforma (escrito sin ejecutar) |
| `calibration_pipeline/test_calibracion_macos_contrato.py` | El pipeline completo sobre el escritorio macOS simulado (TextEdit, Calculadora de tamano fijo, sin permiso de Grabacion de pantalla) y la cancelacion: cancelar mientras se abre no deja perfil ni clics y cierra la ventana propia; cancelar sin calibracion en curso no afecta a la siguiente. | Unitario, multiplataforma (escrito sin ejecutar) |
| `ui_exploration/test_exploracion_amplia_entorno_real.py`, `test_resolvedor_en_vivo_entorno_real.py`, `test_exploracion_visual_entorno_real.py`, `test_vigencia_mapa_entorno_real.py` | Lo mismo sobre las apps propias (`tests/fixtures/gui_panels_app`, `gui_chat_app`, `gui_canvas_app`) con `tests/helpers/app_propia_real.py`. La visual necesita Ollama con qwen3-vl. | GUI real, Windows y macOS; requieren `JARVIS_TEST_GUI_REAL=1` (escritos sin ejecutar) |
| `test_ui_calibration_accuracy_harness.py` | Harness de precision de calibracion UI sobre la fixture en el monitor de pruebas. Incluye: (a) la medida base sobre la fixture maximizada, por fuente de deteccion (UIA accesibilidad, Qwen3-VL vision y fusion), con precision, recall, F1, IoU, error de centro, click correcto, falsos accionables, latencia y recursos CPU/RAM/VRAM contra la verdad-terreno de la fixture, en pixeles fisicos del area cliente; y (b) una matriz controlada de estados de la fixture sin tocar el equipo: ventana maximizada/restaurada, tema claro/oscuro, tamano de fuente, zoom interno, menu abierto, scroll desplazado y control dinamico visible/oculto, midiendo UIA en cada variante y registro JSON de criterios cumplidos por variante. La geometria de referencia [x, y, ancho, alto] logica se convierte a [x1, y1, x2, y2] con la escala DPI real de la ventana. No evalua lo que queda fuera del area cliente, fuera de pantalla o los contenedores de la ventana; lo que cae dentro de un control sin emparejarse cuenta como subelemento. La parte real exige: ninguna fuente con error; UIA con recall, IoU, error de centro y click correcto dentro de los criterios en cada variante; Qwen3-VL con elementos, cajas dentro de la captura, captura reducida antes de enviarla y el centro de Aceptar, Cancelar y Abrir popup dentro de su boton (variante base); latencia maxima. Los informes se guardan en `informe_ui_calibracion_accuracy.json` y `informe_matriz_controlada_calibracion.json`. La parte offscreen valida conversion, ambito, emparejamiento y criterios con datos sinteticos y se ejecuta en cualquier SO. | Unitario (offscreen) + GUI real, Windows; requiere `JARVIS_TEST_GUI_REAL=1` y Ollama instalado con `qwen3-vl:8b-instruct` para la parte real (usa el servidor Ollama de la sesion: lo arranca si no esta en marcha); abre y cierra solo su propia instancia de la fixture, una variante a la vez. |

### 11.8 Deteccion de interfaz y evidencia (`detection/`)

| Fichero | Que prueba | Tipo |
|---|---|---|
| `test_ui_automation_adapter.py` | `UIAutomationAdapter`: contrato, enumeracion del arbol con elementos falsos y arbol real de un Bloc de notas maximizado en el monitor secundario. | Unitario + GUI real **sin variable que lo proteja**; solo Windows |
| `test_ui_automation_framework.py` | Clasificacion por framework (Win32, WPF, Qt, Chromium...) y cobertura; parte real con Bloc de notas. | Igual que el anterior |
| `test_detector_manifest.py` | `DetectorManifest`: estados y persistencia; una clase real exige que UIA y OpenCV esten disponibles y que la entrada de Qwen3-VL compruebe el mismo modelo que usa `Vision` (`qwen3-vl:8b-instruct`). | Unitario + sistema real |
| `test_omniparser_adapter.py` | `OmniParserAdapter` (`icon_detect_v3`). | Unitario + modelo real. Sin el modelo, la parte real **falla** en vez de saltarse |
| `test_paddleocr_adapter.py` | `PaddleOCRAdapter`. | Igual que el anterior |
| `test_window_evidence_validator.py` | `WindowEvidenceValidator`: la evidencia pertenece al PID/ventana objetivo y se rechaza una captura del escritorio entero. | Unitario + GUI real con `JARVIS_TEST_GUI_REAL=1` |
| `test_detection_thresholds.py` | `DetectionThresholds` de `src.hands.detection.calibration_quality_gate`: umbrales por metodo y tipo de control, derivacion desde mediciones, congelado antes de la aceptacion y persistencia. Unitario determinista, sin SO ni GUI. | Unitario |
| `test_calibration_quality_gate_dimensions.py` | `assess_candidate` y `decide_actionability` de `src.hands.detection.calibration_quality_gate`: las cuatro dimensiones de calidad (deteccion, semantica, interactividad y precision geometrica) evaluadas de forma independiente; `QualityAssessment.passed` exige que pasen las cuatro y ninguna puntuacion agregada compensa una dimension insuficiente; decision de accionabilidad para controles deshabilitados, fuera de pantalla, cubiertos, ambiguos, transitorios, de proveedor desconocido o con calidad insuficiente, conservando la definicion logica. Unitario determinista, sin SO ni GUI. | Unitario |
| `test_interaction_environment.py` | `check_interaction_environment` y `InteractionEnvironment` de `src.hands.detection.calibration_quality_gate`: sesion bloqueada, escritorio seguro, elevacion/UAC, contenido protegido, ventana protegida, overlays, minimizada/oculta y permisos; adaptador Windows real sobre Notepad en el monitor secundario derecho. | Unitario + GUI real con `JARVIS_TEST_GUI_REAL=1` |
| `test_verify_before_action.py` | `take_detection_snapshot` y `verify_before_action` de `src.hands.detection.calibration_quality_gate`: deriva entre deteccion y accion (PID/ventana, foco, monitor, escala/DPI, resolucion, caja del control, estado UI, captura obsoleta) con accion proceed/recapture/recalibrate; nunca reusa la deteccion previa. Adaptador de escritorio inyectado. Unitario determinista, sin SO ni GUI. | Unitario |
| `test_ui_calibration_quality_gate.py` | Puerta de calidad y calibracion UI de `src.hands.detection.calibration_quality_gate`: confianza insuficiente, identidad incorrecta, ventana oculta, control deshabilitado/fuera de pantalla, captura obsoleta, caja truncada o fuera de ventana/imagen, solapamiento ambiguo y deriva entre deteccion y accion; incluida la fachada `CalibrationQualityGate.evaluate`. Unitario determinista, sin SO ni GUI. | Unitario |

### 11.9 Elementos de interfaz y coordenadas (`calibration/`)

- `test_ui_elements_real_flow.py`: comportamiento real de `UIElement` y `ApplicationManager` (sin GUI, a pesar del nombre).
- `test_ui_element_description_preservation.py`, `test_ui_element_type_normalization.py`: la descripcion se conserva y el tipo se normaliza al conjunto valido de `CoordinateManager`.
- `test_ui_elements.py`, `test_ui_elements_final.py`, `test_ui_elements_minimal.py`, `test_ui_elements_real.py`, `test_ui_elements_simple.py`, `test_ui_elements_working.py`: seis versiones sucesivas de la misma bateria, todas con mocks. Candidatas a unificarse.

### 11.10 Acciones y ejecutor (`actions/`)

| Fichero | Que prueba |
|---|---|
| `test_action_registry.py` | `ActionRegistry` y `ActionType`. |
| `test_action_preflight.py` | Preflight antes de despachar una accion: la puerta del registro se consulta antes que la funcion, un rechazo impide la llamada y viaja como error estructurado, una puerta que falla no decide; la puerta de produccion bloquea teclado y raton sin permiso del sistema (escritorio simulado) y cualquier accion sobre una herramienta administrativa; `main.py` dice el motivo y las instrucciones sin ejecutar (escrito sin ejecutar). |
| `test_executor.py` | `Executor`, `ExecutionResult`, `ExecutionState`. `process_and_execute` se prueba con una accion `type_text` doblada: no teclea de verdad. |
| `test_resultado_comun.py` | `normalize_action_result` (que cuenta como exito y que como fallo, con su motivo), los tres ejecutores deciden igual, `UnifiedExecutor.last_outcome`, lo que se dice tras un exito sin texto y tras un fallo, y que los efectos solo se anotan si la accion salio bien. Unitario (escrito sin ejecutar). |
| `test_capture_actions.py` | Capturas como acciones sobre un contrato de escritorio doble: PNG real en las Imagenes de un usuario de mentira, "la 2" es la misma que al mover una ventana, sin numero la pantalla en la que se esta, monitor inexistente, ventana sin identificar, region sin area y captura denegada o vacia fallan sin dejar fichero. Unitario (escrito sin ejecutar). |
| `test_executor_state.py` | Actualizacion del estado del mundo por el ejecutor y comparacion con `screen.py`; lee `applications.json` real. |
| `test_executor_goal.py` | `Executor.execute_goal` con un planificador real sobre un catalogo doble y el SO doblado: mira si la aplicacion esta abierta antes de planificar y despues de ejecutar (`goal_verified`), no da por cumplido lo que el sistema no muestra, y el ultimo paso correcto queda guardado con su plan e indice. Objetivo bloqueado por un recurso de interfaz sin calibrar o por una precondicion que falta, y su reanudacion. Calibracion insertada en el plan: se calibra antes del paso que la necesita, si la calibracion falla ese paso no se ejecuta, y con la aplicacion ya calibrada no se calibra. Unitario (escrito sin ejecutar). |
| `test_executor_replan.py` | Fallos, alternativas, cancelacion y reanudacion de un plan con pasos doblados: tipo de cada fallo, reintento solo de pasos seguros, segunda alternativa si la primera falla, limite de replanificaciones, una accion ya probada no se repite, un resultado dudoso (verificacion o tiempo agotado) no se intenta por otra via, los efectos que cuentan son los de la alternativa ejecutada, el plan nuevo del planificador (local o entero) sustituye a lo que quedaba sin repetir lo hecho, `cancel()` y `checkpoint_index`. Unitario (escrito sin ejecutar). |

### 11.11 Planificador (`tests/hands/planner/`)

Todos unitarios, sin aplicaciones ni disco real:

| Fichero | Que prueba |
|---|---|
| `test_node.py`, `test_graph_node.py` | `Node` y nodos del grafo. |
| `test_graph_edge.py`, `test_graph_helpers.py`, `test_graph_builder.py` | Aristas, utilidades y construccion del grafo. |
| `test_state_graph.py`, `test_advanced_state_graph.py` | Grafo de estados y busqueda. |
| `test_route_result.py` | Resultado de una ruta. |
| `test_cache_performance.py` | Cache y metricas de rendimiento. |
| `test_application_integration.py` | `ApplicationKnowledgeIntegrator`. |
| `test_application_knowledge_to_goal.py` | Del conocimiento de aplicaciones a un `Goal`. |
| `test_capabilities_consumible_format.py`, `test_planner_find_nodes_for_capability.py` | Formato de capacidades y busqueda de nodos por capacidad. |
| `test_planner_action_verification.py`, `test_planner_capability_action_traceability.py` | Verificacion de acciones y trazabilidad capacidad -> accion. |
| `test_is_application_available_no_process_name_assumption.py` | La disponibilidad no supone el nombre del proceso. |
| `test_planning_capabilities.py` | `PlanningCapabilityService` (accion real, SO disponible, recursos vigentes, motivos de lo que falta), `split_plannable_nodes`, la puerta del `Planner` (el paso lleva la accion registrada y sus parametros) y `ui_relation` (elementos del mapa con la accion que los pulsa y a donde llevan). |
| `test_task_executor.py` | `TaskExecutor` (HTN), con la cancelacion: abortada sin ejecutar, sin reintento, detiene la jerarquia y se puede retirar. |
| `test_preconditions_effects_contract.py` | Contrato comun de precondiciones y efectos: cada tipo de condicion, datos ausentes y formas que no se entienden con su motivo; la misma condicion tipada da lo mismo en el registro, el nodo, el gestor, el planificador, su grafo y los dos ejecutores; efectos todos o ninguno; el registro dice que precondiciones faltan; ninguna accion registrada exige un hecho que nadie produce; y en el ejecutor de planes, el de tareas y el de `main.py`, la accion solo se ejecuta con sus precondiciones cumplidas y solo deja efectos tras una ejecucion verificada (escrito sin ejecutar). |
| `graph/test_graph_transiciones.py` | Transiciones del grafo: efectos de texto, diccionario u `Effect`, aplicacion atomica, hechos contrarios, arista paralela mas barata, mensaje distinto al agotar el limite, `GraphBuilder.build` sobre copias y con aristas declaradas (escrito sin ejecutar). |
| `graph/test_heuristic.py` | Heuristicas: valores finitos y no negativos, y que la del planificador es constante (A* como Dijkstra) (escrito sin ejecutar). |
| `planner/test_planner_goal_plan.py` | Del objetivo al plan con un catalogo doble de dos aplicaciones: solo nodos de la aplicacion del objetivo, plan vacio o que no llega al objetivo -> `FAILED` con motivo, `validate_plan` senala cada paso que no se puede ejecutar, A* da ruta y transicion y cae al determinista con el motivo, resultado serializable (escrito sin ejecutar). |
| `planner/test_planner_ui_resources.py` | Recursos de interfaz en los planes: la alternativa conserva su nombre, un elemento desconocido se distingue de uno sin calibrar y el paso lleva identificadores, no coordenadas (se puede guardar en JSON) (escrito sin ejecutar). |
| `planner/test_planner_calibration_insertion.py` | `Planner._insert_calibration_steps`: la calibracion se antepone al paso que la necesita, una por aplicacion, y no se inserta si la aplicacion ya esta calibrada, no esta en el catalogo, no existe la accion de calibrar o el catalogo falla (escrito sin ejecutar). |
| `planner/test_planner_htn_fallback.py` | Plan desde el metodo HTN y pasos de restricciones: una aplicacion del catalogo sin capacidades y una direccion web se planifican con su hoja HTN; no se usa con una aplicacion desconocida, con una que si declara la capacidad pero no cumple sus precondiciones, ni con los nodos que da quien llama; `monitor=N` y `window=maximized` son pasos despues de abrir (o los unicos si ya estaba abierta) y no se repiten; restricciones contradictorias. Unitario (escrito sin ejecutar). |
| `planner/test_planner_replan.py` | `Planner.replan`: indice fuera del plan, objetivo abortado o caducado, cambio local con otra forma de la misma capacidad, alternativa que no cumple sus precondiciones, misma capacidad de otra aplicacion, alternativa sin accion registrada, rechazo del plan que empieza por el paso fallido y categoria de la accion en el paso (escrito sin ejecutar). |
| `test_htn_manager.py` | `HTNManager` de extremo a extremo con el `TaskExecutor` real y un registro de acciones doblado: abrir una aplicacion como una hoja con su accion, fallo con su error estructurado, tipo sin metodo, precondiciones no cumplidas, destino que no es texto, descomposicion secuencial e iterativa, cancelacion a mitad y que el objetivo siguiente no la herede; resultado sin campo de exito, limite propio de la tarea y tarea nula. (Escrito sin ejecutar.) |

### 11.12 Otros

- `test_paquete_hands.py`: lo que exporta el paquete `src.hands`.
- `browsers/test_chrome_acciones.py`: las acciones de Chrome lanzan cuando algo falla, `abrir_chrome` delega en `open_application`, `cerrar_chrome` es destructiva y cada accion esta registrada una sola vez. Unitario (escrito sin ejecutar).

### 11.13 Pruebas de plataforma de escritorio (tests/desktop/)

- `test_desktop_platform_adapter_selection.py`: seleccion del adaptador de escritorio por SO detectado, error explicito sin adaptador, imports nativos perezosos, importacion del paquete en Windows y macOS, capacidades declaradas y marcadores de plataforma en requirements. Unitario, determinista, sin GUI ni SO real.
- `test_desktop_platform_contract.py`: contrato de plataforma (seleccion de adaptador, capacidades, errores normalizados y modelos de geometria) y adaptador macOS con frontera nativa sintetica (Retina 2x, dos y tres monitores, origen negativo, monitor vertical, permisos denegados y concedidos), ejecutado en Windows. Incluye enumeracion real de monitores Windows con todos los campos de DisplayInfo (identificador estable, rectangulo, origen, resolucion, area de trabajo, escala/DPI, rotacion, orientacion, frecuencia, principal) y reenumeracion fresca sin dimensiones historicas. La verificacion real del adaptador macOS queda pendiente en `mejora/pendientes_macos.txt` (regla 3 del roadmap).
- `test_macos_escritorio_simulado.py`: adaptador macOS sobre `tests/fixtures/simulated_mac_desktop.py` (frontera nativa simulada): ventana en primer plano por AX, Dock sin contar como superposicion, ventanas de tamano fijo, filas y pestanas seleccionables. Unitario, pasa tambien en Windows (escrito sin ejecutar). Tambien el arrastre: pulsar, tres eventos de arrastre y soltar, y el boton se suelta aunque falle un evento.
- `test_monitor_topology.py`: modelo de topologia de monitores (relaciones izquierda/derecha/arriba/abajo, monitores centrales, tamano relativo, orientacion, principal, huella digital de topologia y consultas de punto/rectangulo/orden visual) con topologias sinteticas (1, 2, 3 y 4 monitores, origenes negativos, retrato/paisaje). Incluye integracion real en Windows que lee la topologia real via `get_current_topology()` sin modificar el equipo. Unitario, determinista, sin GUI.
- `test_monitor_policies.py`: politicas de monitor destino: `TargetMonitorPolicy` (producto: usuario, aplicacion ya abierta, preferencia configurada, ventana activa, puntero, principal; orden configurable) y `TestMonitorPolicy` (pruebas GUI: monitor no principal mas a la derecha por geometria real; con un solo monitor, ese). Ninguna usa indices fijos. Unitarias con geometria sintetica e integracion real en Windows que solo lee la topologia del equipo.
- `test_topology_watcher.py`: deteccion de conexion/desconexion de monitores y cambios de escala en ejecucion: `TopologyWatcher` con baseline, check, assert_unchanged, start/stop de listener y diff_topologies; comprobacion de fingerprint antes de cada accion espacial. Unitarias con adaptador mockeado (20) e integracion real en Windows (3) sobre get_current_topology() sin modificar el equipo.
- `test_monitor_topology_selection.py`: `resolve_monitor_reference` con topologias sinteticas (1, 2, 3 y 4 monitores, origenes negativos, vertical, escalas mixtas, referencias resueltas y ambiguas) e integracion real de solo lectura en Windows. Unitario, determinista, sin GUI.
- `test_window_dpi_info_entorno_real.py`: GUI real en Windows, requiere `JARVIS_TEST_GUI_REAL=1`. Abre una unica instancia de Notepad, la mueve al monitor no principal mas a la derecha (politica de pruebas de `TestMonitorPolicy`) y verifica que `get_window_dpi_info` devuelve el DPI real de la ventana (`GetDpiForWindow`), el DPI del monitor (`GetDpiForMonitor`), la awareness de la ventana, la awareness del proceso y la awareness de JARVIS, sin tocar Visual Studio Code ni ventanas preexistentes del usuario. Cierra solo la ventana que abrio. Integracion real sobre ventana propia.

### 11.14 Input (input/)

| Fichero | Que prueba | Tipo |
|---|---|---|
| `test_click_element_verificacion_puntero.py` | `click_element` verifica el puntero antes de cada clic (tambien doble y triple clic, y `drag_between`, que verifica el origen y suelta el boton si el arrastre falla): movimiento absoluto, lectura de la posicion real, ventana y control bajo el puntero, tolerancia absoluta y relativa, aborto sin clic, respaldo pyautogui y failsafe. Con adaptador de escritorio falso, sin GUI real. | Unitario |
| `keyboard/test_teclado_contrato.py` | Teclado sobre un contrato doble: teclas logicas (copiar es `primary_modifier`+C), alias de teclas, intervalo, foco de la ventana pedida antes de teclear, respaldo `pyautogui` solo cuando el contrato no soporta la operacion, `close_window` ordenado, `open_start_menu` fuera de Windows, nada en la ventana del propio JARVIS ni sobre el escritorio, el atajo de cada sistema, el motivo de cada fallo y que copiar no apaga JARVIS. | Unitario (escrito sin ejecutar) |
| `test_click_verificacion_puntero_entorno_real.py` | `click_element` contra una ventana propia de Notepad en el monitor de pruebas: clic verificado sobre el area cliente, aborto cuando la caja esperada no contiene el destino y cuando la ventana bajo el puntero no es la objetivo. Requiere `JARVIS_TEST_GUI_REAL=1`. | GUI real, Windows |

## 12. `tests/core` y `tests/experimental`

`tests/core/` prueba `src/core/`; `tests/experimental/` prueba los modulos de `src/experimental/`.

| Fichero o carpeta | Que prueba |
|---|---|
| `tests/core/test_log.py` | Sistema unico de logs: `get_logger`, fichero y consola de `setup_logging`, nombres sin prefijo `src.`, sin handlers duplicados. Se puede ejecutar en cualquier sistema. |
| `tests/core/ui_element_model/test_ui_element_behavior.py`, `tests/core/ui_element_model/test_ui_element_type_description.py`, `tests/core/ui_element_model/test_ui_elements_structure.py` | Modelo de elementos de interfaz (descritos en la seccion 9). |
| `tests/experimental/test_jarvis_logging_format.py` | Las funciones `log_jarvis_*` aceptan argumentos posicionales al estilo de `logging` y no fallan si el formato no encaja. |
| `tests/core/ui_element_model/test_element_classification.py` | `classify_element` y sus 8 categorias; solo `UIA_ACTIONABLE` acredita interactividad verificada. |
| `tests/core/test_test_result_categorizer.py` | `TestResultCategorizer`: las categorias nunca se mezclan. |
| `tests/core/ollama_server/test_ollama_server.py` | `src/core/ollama_server.py`: direccion (`OLLAMA_HOST`, local o remota), busqueda del ejecutable y ciclo de vida con procesos reales usando el servidor falso `tests/fixtures/ollama_falso/servidor_ollama_falso.py` en un puerto libre: arranque y espera, reutilizacion de un servidor ajeno sin cerrarlo, cierre del servidor, su runner y el vigilante, error con la salida del proceso si termina al arrancar o no responde a tiempo, y cierre por el vigilante cuando el proceso que lo arranco muere de golpe. No toca el Ollama real; se ejecuta en cualquier sistema. |
| `tests/core/ollama_server/test_ollama_server_entorno_real.py` | `ollama serve` real en un puerto libre: responde con su version, el cliente `ollama` lista los modelos instalados a traves de el y al cerrarlo no queda ningun proceso; el servidor del usuario no cambia. No carga modelos. Sistema real: falla (no se salta) si Ollama no esta instalado. |
| `test_contextual_pattern_recognizer.py` | `ContextualPatternRecognizer` (bateria actual). |
| `test_contextual_pattern_recognizer_legacy.py` | La misma clase (bateria antigua). |
| `test_meta_learning_system.py` | `MetaLearningSystem`. |
| `test_pattern_analyzer.py` | `PatternAnalyzer`. |
| `test_performance_optimizer.py` | `PerformanceOptimizer` (psutil y scikit-learn reales). |
| `test_adaptive_learning_engine.py` y `adaptive_learning_engine/` (`test_adaptive_learning_engine_original.py`, `test_goal_adaptation_learning_loop.py`) | `AdaptiveLearningEngine` con modelos reales de scikit-learn. **El fichero suelto repite los tests de la carpeta.** |
| `test_dynamic_resource_allocator.py` y `dynamic_resource_allocator/` (`test_dynamic_resource_allocator_allocate_simple.py`, `test_dynamic_resource_allocator_allocate.py`, `test_dynamic_resource_allocator_allocation.py`, `test_dynamic_resource_allocator_inventory.py`, `test_dynamic_resource_allocator_priority_conflicts.py`, `test_dynamic_resource_allocator_release.py`, `test_dynamic_resource_allocator_integration.py`) | `DynamicResourceAllocator`. **El fichero suelto repite los tests de la carpeta.** |
| `test_adaptive_goal_system.py`, `test_architectural_evolution_manager.py`, `test_auto_improvement_system.py`, `test_self_improvement_system.py` | Vacios. |

### `tests/experimental/contextual_adaptation_engine/`

Prueba `ContextualAdaptationEngine` con el motor real y ficheros reales. Si no se le pasa `data_dir`, el motor usa la carpeta real `data/`.

- **Transferencia entre contextos:** `test_cross_context_knowledge_transfer.py`, `test_cross_context_units.py`, `test_cross_context_confidence_feedback.py`, `test_context_compatibility.py`, `test_context_model_origin_destination.py`, `test_transfer_recommendations.py`, `test_contextual_features_signals.py`.
- **Adaptacion de objetivos:** `test_goal_adaptation_proposal.py`, `test_goal_adaptation_representation.py`, `test_adapted_goal_validation.py`, `test_goal_adaptation_feedback.py`, `test_goal_adaptation_evidence_valid.py`, `test_goal_adaptation_evidence_insufficient.py`, `test_adaptation_does_not_break_planner_executor.py`, `test_evolutionary_strategy_optimizer.py`.
- **Persistencia y reinicio:** `test_goal_adaptation_feedback_persistence.py`, `test_goal_adaptation_persistence_simple.py`, `test_goal_adaptation_persistence_real.py`, `test_load_goal_adaptation_feedback.py`, `test_goal_adaptation_strategy_persistence.py`, `test_goal_adaptation_learned_strategy_persistence.py`, `test_goal_adaptation_strategy_restart_verification.py`, `test_goal_adaptation_pattern_persistence.py`, `test_goal_adaptation_pattern_load.py`, `test_goal_adaptation_pattern_restart_verification.py`, `test_goal_adaptation_restart_compatibility.py`, `test_goal_adaptation_conservation.py`, `test_goal_adaptation_forgetting.py`.
- **Datos corruptos y recuperacion:** `test_corrupt_data.py`, `test_absent_storage_and_sections.py`, `test_goal_adaptation_corrupted_list_section.py`, `test_goal_adaptation_fabricated_identity.py`, `test_goal_adaptation_condition_pattern_default.py`, `test_goal_adaptation_recoverable.py`, `test_goal_adaptation_recovery_partial.py`, `test_goal_adaptation_rejection_runtime.py`, `test_goal_adaptation_total_loss_fallback.py`, `test_goal_adaptation_total_loss_fallback_implemented.py`, `test_goal_adaptation_total_corruption.py`. Varios comprueban con un hash que la carpeta real `data/` no cambia.
- **Guardia:** `test_goal_adaptation_production_data_clean.py` comprueba que no quedan restos de tests en `data/` y que los tests que escriben pasan `data_dir`.
- **Sin aserciones (depuracion antigua):** `test_direct.py`, `test_final.py` (identicos) y `test_simple.py`.
- **Sondas manuales:** `_cae_sondas_base.py` (biblioteca comun), `corruption_criteria_real.py`, `identify_recoverable_real.py`, `identify_fallback_real.py`, `verify_rejection_real.py`. Se ejecutan con `python <fichero>.py` y trabajan en carpetas temporales. Algunos tests las cargan por ruta.

### 11.15 Ejecutor de `main.py` (`tests/tools/`)

- `test_unified_executor_argumentos.py`: `UnifiedExecutor.process_and_execute` con un registro doblado: argumentos sin comillas, posicionales y con nombre; lo que escribe `Brain._command_text` lo entiende el ejecutor; un argumento que no es literal ni texto simple se rechaza; una accion que pregunta o un error ambiguo dejan la solicitud en el canal de aclaracion y la respuesta repite la accion con lo elegido. Unitario (escrito sin ejecutar).
- `test_ficheros_de_texto.py`: `read_text_file`, `write_text_file` y `overwrite_text_file` con la carpeta permitida en `tmp_path`: UTF-8, no pisar, sobrescribir como accion destructiva aparte, `..`, ruta ajena y enlace simbolico rechazados, fichero enorme, y un fallo a mitad no deja fichero a medias ni temporales. Unitario (escrito sin ejecutar).
- `test_unified_executor_goal.py`: `UnifiedExecutor.execute_goal` con `Executor` y `Planner` reales, registro de acciones propio y el sistema simulado: abrir una aplicacion conocida, una sin capacidades declaradas (metodo HTN), ya abierta, navegar, restricciones como pasos, aplicacion desconocida y accion sin registrar (None), confirmacion al cerrar y cierre unico al aceptar, nombre ambiguo, preflight que bloquea, fallo del primer paso y del segundo, cancelacion y exito que el sistema no confirma. En todos, cada accion se llama una sola vez. Unitario (escrito sin ejecutar).

## 13. Scripts manuales (no los recoge pytest)

`scripts/medir_corpus_voz.py` mide el reconocimiento de voz con el corpus local `data/ear/corpus/manifiesto.json` (WER, acierto de aplicacion e intencion antes y despues de la correccion). El corpus no se sube a git.

En `tests/hands/apps/`, `tests/hands/inventory/` y `tests/hands/launch/`:

| Fichero | Que hace |
|---|---|
| `_probe_calc.py` | Resuelve y valida `calc.exe` con el preflight e imprime el resultado. |
| `_probe_inventario.py` | Lee (solo lectura) maquinas, volumenes y candidatos de `data/system_inventory.sqlite3`. Ejecutar desde la raiz. |
| `_tmp_all_windows.py`, `_tmp_vscode_windows.py`, `_tmp_vscode_rect.py` | Listados de ventanas para depurar. `_tmp_vscode_rect.py` usa un PID fijo ya invalido. |
| `_tmp_ciclo_3_8_5_6_6.py` | Ciclo completo de lanzamiento; sustituido por `test_ciclo_completo_apertura_cerrar_entorno_real.py`. |
| `verificacion_real_inventario_8_3.py`, `verificacion_real_inventario_8_4.py`, `verificacion_real_inventario_8_5.py`, `verificacion_real_inventario_8_6.py`, `verificacion_real_inventario_8_7.py`, `verificacion_real_inventario_8_8.py`, `verificacion_real_inventario_8_9.py`, `verificacion_real_inventario_8_10.py` | Verificaciones reales del inventario (escaneo acotado, permisos, logs, retencion, rendimiento, respuesta durante el escaneo). Usan bases temporales. |
| `verify_38514119_real.py` | Lee la base real y registra candidatos en una memoria temporal. |
| `verify_preflight_packaged_app.py` | Preflight de una aplicacion empaquetada (AppX). No abre nada. |
| `test_escaneo_volumenes_locales_completo_entorno_real.py` | Escaneo completo de los volumenes locales fijos hacia la base real, con contraste por carpeta de primer nivel. Desactivado en pytest (`__test__ = False`), exige `JARVIS_AUTORIZAR_ESCANEO_VOLUMEN_GLOBAL=1` para raices de volumen y prohibido por las reglas del proyecto. |

## 14. Problemas conocidos de la bateria

1. **Pruebas sin ejecutar:** las de la seccion 15 y las marcadas "escrito sin ejecutar" pueden fallar por un error de la propia prueba.
2. **Escrituras en datos reales:** `test_lanzamiento_discord_entorno_real.py` puede modificar `data/system_inventory.sqlite3`; los tests del motor de adaptacion creados sin `data_dir` usan `data/`.
3. **Fallan en vez de saltarse:** `test_omniparser_adapter.py` y `test_paddleocr_adapter.py` importan `skipIf` pero no lo usan; los tests de Ollama real; `test_adaptive_capture_gui_real.py` sin la variable.
4. **`test_dxcam_capture_core.py`** supone un monitor 4K y otro a su derecha; lo que necesita `dxcam` se salta fuera de Windows.
5. **Sin aserciones:** `test_direct.py`, `test_final.py` y `test_simple.py` no comprueban nada (propuestos para retirar en `mejora/plan_limpieza_fase21.txt`).
6. **Duplicados:** `test_adaptive_learning_engine.py` y `test_dynamic_resource_allocator.py` repiten sus carpetas; seis variantes de `test_ui_elements*.py`; `test_direct.py` y `test_final.py` son identicos; `test_application_consumers_real_model.py` y `test_consumer_api_compatibility.py` casi iguales; dos ficheros de `get_discovery_source_report`.
7. **Ficheros vacios:** cuatro en `tests/experimental`.
8. **Rutas fijas de un equipo:** Discord y Edge en `test_lanzamiento_discord_entorno_real.py` y `test_apertura_aplicaciones_inocuas_entorno_real.py`; un `sys.path` a `c:\Informatica\...` en `windows/test_window_verification.py`.
9. **Tests atados a un defecto:** `test_ui_element_type_description.py` comprueba que la descripcion se pierde; fallara cuando se corrija.
10. **`tests/experimental/adaptive_learning_engine/test_adaptive_learning_engine.py`** empieza con una marca BOM UTF-8.
11. **`test_visual_ui_detector_fusion.py`** define dos veces las funciones de bloqueo GUI (la segunda anula a la primera).

## 15. Arranque, instalacion, automejora y herramientas

Todos escritos sin ejecutar. Salvo donde se dice, usan dobles o `tmp_path` y valen igual en Windows y en macOS.

### `tests/deployment/` - un equipo nuevo

| Fichero | Que prueba | Tipo |
|---|---|---|
| `test_startup_check.py` | Cuando no se puede arrancar y con que frase, y que falta en el equipo (Ollama, modelos, microfono, Whisper, voz, permisos) con lo que se pierde. | Unitario |
| `test_main_una_orden.py` | Que hace `main.py` con una frase: por que via se atiende, que se dice y que se guarda; una orden que falla, una pregunta larga, voces, `--texto`, el fin de la entrada y lo que se guarda al apagar. | Unitario |
| `test_dependency_bootstrap_clean_environment.py` | El instalador: que es imprescindible (leyendo lo que importa el arranque), que es un aviso, un `.venv` a medias y que solo dice como arrancar si se puede. Con `JARVIS_TEST_DESPLIEGUE_REAL=1`, las dependencias de este equipo. | Unitario + equipo real |
| `test_first_run_storage_initialization.py` | Los almacenes en una carpeta vacia: sin ficheros hasta que hay algo que guardar, recuperacion al reiniciar, inventario privado y vacio. | Integracion |
| `test_clean_environment_preconditions.py` | Lo que JARVIS escribe en un equipo lo ignora git, y lo que hace falta para arrancar viaja. | Integracion (usa `git check-ignore`) |
| `test_main_clean_start_entorno_real.py` | `main.py --texto --sin-inventario` de verdad: arranca, contesta, se apaga y vuelve a arrancar. | Equipo real, `JARVIS_TEST_DESPLIEGUE_REAL=1` |
| `test_application_platform_adapters_entorno_real.py` | Lo que declara el adaptador de este sistema frente a lo que consigue: monitores, ventanas, controles, captura y puntero. Solo mira. | Equipo real, `JARVIS_TEST_DESPLIEGUE_REAL=1` |
| `test_all_launchable_applications_acceptance_entorno_real.py` | Abre y cierra los programas de `JARVIS_APLICACIONES_ACEPTACION`. | GUI real |

La calibracion, el aislamiento entre equipos y los rechazos al lanzar en un equipo nuevo ya los cubren `test_aceptacion_calibracion_entorno_real.py`, `test_application_entities_machine_resolution.py`, `test_calibration_profile_storage.py` y `test_platform_launch_service.py`.

### `tests/automejora/` - "jarvis mejorate"

| Fichero | Que prueba |
|---|---|
| `test_orden_mejorate.py` | Solo la frase que empieza por "jarvis mejorate" es la orden. |
| `test_orden_de_voz_automejora.py` | Que se pregunta antes de empezar, cuando no se hace nada, y continuar, dejar o cancelar una mejora a medias; el cerrojo y cuando valen los tests de la copia. |
| `test_automejora_continuidad_estado.py` | El puntero y la operacion se guardan enteros y se reanudan. |
| `test_roadmap_hojas.py` | Unidades, hojas, hoja siguiente y fase nueva del roadmap. |
| `test_solicitud_mejora.py` | Que se envia, que se omite si no cabe y que nada personal sale. |
| `test_paquete_prompts.py` | Cada regla que valida lo que devuelve el proveedor. |
| `test_proveedor_chatgpt.py` | La peticion y los errores del proveedor con un transporte doble. Sin red. |
| `test_asistente_vscode.py` | La instancia aislada de VS Code con el escritorio doblado. No abre nada. |
| `test_edicion_aislada_y_reversion.py`, `test_proteccion_workspace_usuario.py` | La copia de trabajo, lo que se incorpora, lo que no se puede tocar y la vuelta atras. |
| `test_ciclo_automejora.py` | El ciclo completo con el proveedor y el asistente doblados: ediciones del usuario por medio, cortes, prompts bloqueados que se continuan y cierres repetidos. |

### Aprendizaje, memoria, voz y nucleo

| Fichero | Que prueba | Tipo |
|---|---|---|
| `tests/hands/planner/test_learning_costs.py` | Costes aprendidos: muestras, limites, vuelta atras, reinicio, fichero roto, y que cada accion cuenta una sola vez. | Unitario |
| `tests/hands/planner/test_learning_costs_entorno_real.py` | Lo mismo con las duraciones de `verify_target_monitor`. | Equipo real, `JARVIS_TEST_GUI_REAL=1` |
| `tests/memory/test_application_usage_profile.py` | Perfil de uso: cuando hay preferencia, que no se guarda, permiso del usuario y para que sirve. | Unitario |
| `tests/memory/test_application_usage_tracking_entorno_real.py` | El tiempo en primer plano de una ventana de verdad. | GUI real, Windows y macOS |
| `tests/memory/storage/test_catalogo_inicial.py` | El catalogo inicial completa lo guardado y nunca lo pisa. | Integracion |
| `tests/mouth/test_reproduccion_por_plataforma.py` | Con que se reproduce la voz en cada sistema, que el audio temporal se borra y que una respuesta larga se dice entera. | Unitario |
| `tests/core/test_deadline.py`, `tests/core/test_config_tolerante.py` | Limite de tiempo de una llamada; configuracion con BOM, nulos o ilegible. | Unitario |
| `tests/core/test_atomic_write.py` | Guardar conserva los permisos; un fichero estropeado se aparta y uno que ahora no se puede leer no se pisa, en cada almacen que lo usa. | Integracion |
| `tests/mouth/test_spelling.py` | Las cifras en palabras y cada grafia del espanol con un sonido que el modelo tiene. | Unitario |
| `tests/core/test_operation_errors.py` | Errores estructurados, redaccion de datos sensibles, reintentos acotados e idempotencia. | Unitario |
| `tests/core/test_imports_estaticos.py` | Leyendo el codigo: todo se puede analizar, cada import existe, JARVIS no depende de lo experimental y no hay dos pruebas con el mismo nombre. | Estatico |

### Herramientas y ejecutor

| Fichero | Que prueba |
|---|---|
| `tests/tools/test_unified_executor_resultado.py` | Como acaba un comando: una sola ejecucion, lo que se dice y `last_outcome`. |
| `tests/tools/test_comandos_heredados.py` | `abrir_<aplicacion>`/`cerrar_<aplicacion>` y que todos los aliases del proyecto llevan a algo. |
| `tests/tools/test_api_publica_legacy.py` | Los nombres y firmas que otros usan desde fuera. |
| `tests/tools/test_contexto_del_sistema.py` | Los programas abiertos en el contexto del modelo, y que sus titulos no llegan a el. |
| `tests/scripts/test_probar_voz.py` | Cuando se da por entendido lo que JARVIS dice. |
| `tests/scripts/test_prueba_global.py` | La prueba global: no pregunta nada, comprueba cada orden por lo que ha pasado, no se para con un fallo, se puede continuar, no ensena datos personales, reparte un resultado enorme en ficheros que caben en GitHub y solo sube el resultado. |
| `tests/scripts/test_inventario_proyecto.py`, `tests/scripts/test_datos_portables.py` | Los guiones de `scripts/`: no escriben en el proyecto, no ensenan nombres de datos y encuentran lo que no debe viajar. |

### Aplicaciones, inventario y calibracion que no estaban en las tablas

| Fichero | Que prueba | Tipo |
|---|---|---|
| `tests/hands/apps/test_platform_launch_contract.py`, `tests/hands/apps/test_launch_macos.py` | El contrato de lanzamiento y sus adaptadores de Windows y macOS con la frontera del sistema doblada. | Unitario |
| `tests/hands/apps/test_paginas_web.py` | Las paginas del catalogo se abren por su direccion. | Unitario |
| `tests/hands/apps/application_discovery/test_candidatos_locales_por_nombre.py`, `tests/hands/apps/application_discovery/test_registrar_candidatos_desde_inventario.py`, `tests/hands/inventory/system_inventory_storage/test_upsert_application_candidates.py` | Candidatos de aplicacion desde el inventario ya escaneado, en SQLite temporal. | Integracion |
| `tests/hands/apps/application_launch_classifier/test_cache_accesos_directos.py` | Destinos de accesos directos por lotes y en cache. | Unitario |
| `tests/hands/calibration/calibration_pipeline/test_integracion_pipeline_unico.py`, `tests/hands/calibration/calibration_pipeline/test_recover_profile.py` | Una sola via de calibracion y cuando se recupera un perfil. | Integracion |
| `tests/hands/calibration/calibration_pipeline/test_aceptacion_calibracion_entorno_real.py`, `tests/hands/calibration/calibration_pipeline/test_calibracion_cada_monitor_entorno_real.py`, `tests/hands/calibration/calibration_pipeline/test_recuperacion_perfil_reinicio_entorno_real.py` | Calibracion completa, en cada monitor y recuperada tras reiniciar. | GUI real, Windows |
| `tests/hands/calibration/coordinate_spaces/test_elemento_bajo_el_puntero.py` | Si lo que hay bajo el puntero es el control, no lo es o no se sabe. | Unitario |
| `tests/hands/calibration/ui_exploration/test_ui_exploration_state_map.py` | Mapa de estados y explorador. | Unitario |
| `tests/desktop/test_own_window.py` | La ventana desde la que corre JARVIS se reconoce por los procesos que lo han lanzado. | Unitario |
| `tests/desktop/test_screen_manager_fuera_de_windows.py` | En macOS, los monitores son los que hay, de izquierda a derecha y en puntos. | Unitario |
| `tests/desktop/test_accessibility_tree_normalization.py` | El arbol de accesibilidad de los dos sistemas en un solo modelo. | Unitario |
| `tests/fixtures/gui_panels_app/test_panels_fixture_unit.py` | La aplicacion de botones que usan las pruebas reales. Necesita PySide6. | Unitario |

## 16. La prueba global

Doble clic en `prueba_global.bat` (Windows) o `prueba_global.command` (macOS) y nada mas. Lanza `scripts/prueba_global.py`: baja la ultima version de JARVIS, instala lo que falte, hace todos los pasos y sube el resultado a GitHub. Despues espera: en cuanto hay correcciones en GitHub vuelve a empezar con ellas, las veces que haga falta, hasta que salga todo bien; entonces se cierra. No pregunta nada ni espera a que se pulse una tecla. Cada pasada tarda alrededor de una hora; mientras tanto no hay que usar el ordenador ni bloquear la pantalla, porque abre y cierra ventanas.

| Orden | Paso | Como se comprueba |
|---|---|---|
| 1 | Este ordenador | Apunta el sistema y la version |
| 2 | Lo que JARVIS necesita: paquetes, Ollama y modelos | Lo que falte lo instala (`install_jarvis.py --si`). Si Ollama esta cerrado lo abre, y lo cierra al acabar el paso: despues tiene que abrirlo JARVIS |
| 3 | Permisos (solo macOS) | Dice cuales faltan y sigue |
| 4 | Todas las pruebas que no abren nada, carpeta a carpeta | pytest |
| 5 | Las que abren ventanas de verdad, fichero a fichero | pytest |
| 6 | Ordenes escritas: arranca JARVIS y le escribe trece | Mira que ventanas hay antes y despues de cada una, y lo que contesta (`_ordenes`) |
| 7 | La voz y el oido | JARVIS dice unas frases y las transcribe el mismo (`scripts/probar_voz.py`) |
| 8 | Medidas y diagnostico | Su salida va entera al resultado |
| 9 | Si la automejora esta configurada (no envia nada) | Lee la configuracion |

- **Nada la para.** Un paso que falla o se cuelga se corta, se anota y se sigue. La pantalla dice que prueba esta en marcha y desde cuando. Una prueba que pasa de 5 minutos (10 si abre ventanas) falla ella sola y las demas de su carpeta siguen (`pytest_runtest_protocol` en `tests/conftest.py`); si no se deja cortar, un minuto despues se cierra pytest y la carpeta se repite fichero a fichero. Tambien se corta el programa que no escribe nada en ese tiempo y el pytest que ha acabado y no se cierra. Con Ctrl+C se salta solo lo que este en marcha. Si se cierra la ventana se cierra tambien lo que estuviera lanzado, y al volver a abrirla sigue por donde iba; si mientras tanto ha cambiado el codigo, empieza de cero.
- **Una pasada no puede durar mas de tres horas** (`LIMITE_PASADA`): a partir de ahi no empieza mas pasos, y con media hora mas se corta. Va en su propio proceso, y quien la lanza no hace mas que subir el resultado y mirar GitHub cada minuto. Si una correccion estropea la prueba misma, el resultado dice por que y sigue esperando otra.
- **Los dos pasos largos se suben segun acaban,** sin esperar al final: se puede ir corrigiendo mientras sigue.
- **Lo que ya estuviera abierto no se toca:** con el Bloc de notas, la calculadora o Chrome abiertos al empezar, lo que los necesita cerrados se salta y se dice. Si no se pueden mirar las ventanas, se da por abierto.
- **No comprueba** el microfono de verdad ni como suena la voz: para eso hace falta alguien.
- **Cada prueba se pasa una vez:** los ficheros que tocan el equipo de verdad van en el paso 5, enteros, y no en el 4.
- **Resultado:** `resultado_prueba_global/resultado_windows_01.txt` (o `resultado_macos_01.txt`), con el resumen, los fallos juntos y despues la salida completa de cada paso. Ningun fichero pasa de 20 MB (GitHub admite 100 MB con git y 25 MB desde la web): si no cabe, sigue en `..._02.txt`, `..._03.txt`... El de un sistema no toca el del otro.
- **Privacidad:** se quitan la carpeta y el nombre del usuario, el nombre del equipo, los correos, los titulos de las ventanas (salvo los de las ventanas de prueba), los ficheros de sus carpetas (Documentos, Escritorio, Descargas...), las claves y contrasenas y que programas usa mas. La carpeta del proyecto sale como `<JARVIS>`. `--tapar CARPETA` hace lo mismo con los `.txt` de otra carpeta; lo usa `cerrar_unidad.bat`. El repositorio es publico, y solo se suben esos ficheros.
- **Subirlo:** al acabar prepara aparte un commit que solo lleva el resultado de ese sistema, comprueba que va dentro y que no toca nada mas, y lo sube sin forzar nada. Ni los cambios sin guardar ni los commits sin subir de ese equipo van con el. Si no lo consigue, al volver a abrirla solo intenta subirlo.
- **Actualizarse:** al abrirse baja lo ultimo de la rama. Si estorban cambios sin guardar, los aparta con `git stash`; una mezcla a medias no la toca.
- **Nunca** escanea el disco entero, cierra programas que no haya abierto ni envia nada a OpenAI.
