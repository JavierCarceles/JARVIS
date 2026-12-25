# JARVIS

Asistente de voz en espanol para el ordenador: escucha lo que dices, lo interpreta con un modelo de lenguaje local (Ollama), ejecuta acciones (abrir aplicaciones, navegar, teclado, raton, calibrar interfaces) y responde hablando.

Este documento explica como esta organizado el codigo, que hace cada parte, que se usa realmente al ejecutar JARVIS y que limitaciones conocidas tiene. Describe el codigo tal como es hoy.

Otros documentos:

- `docs/readme/README_DATA.md`: ficheros de datos (`data/`, `config/`, `models/`).
- `docs/readme/README_TESTS.md`: bateria de tests.
- `mejora/`: roadmap y reglas del proceso de desarrollo (no es documentacion del codigo).

## Indice

1. [Que es y como esta construido](#1-que-es-y-como-esta-construido)
2. [Como funciona hoy (`main.py`)](#2-como-funciona-hoy-mainpy)
3. [Instalacion y arranque](#3-instalacion-y-arranque)
4. [Estructura del proyecto](#4-estructura-del-proyecto)
5. [Cerebro, oido, boca y herramientas](#5-cerebro-oido-boca-y-herramientas)
6. [Ojos: captura y vision (`src/eyes/`)](#6-ojos-captura-y-vision-srceyes)
7. [Manos: aplicaciones, calibracion y acciones (`src/hands/`)](#7-manos-aplicaciones-calibracion-y-acciones-srchands)
8. [Planificacion (`src/hands/planner/`)](#8-planificacion-srchandsplanner)
9. [Memoria (`src/memory/`)](#9-memoria-srcmemory)
10. [Nucleo, escritorio y experimental](#10-nucleo-escritorio-y-experimental)
11. [Configuracion y logs](#11-configuracion-y-logs)
12. [Windows y macOS](#12-windows-y-macos)
13. [Problemas conocidos](#13-problemas-conocidos)
14. [Como mantener este documento](#14-como-mantener-este-documento)

---

## 1. Que es y como esta construido

JARVIS se organiza como un cuerpo:

| Parte | Carpeta | Que hace |
|---|---|---|
| Oido | `src/ear/` | Graba el microfono y transcribe con Whisper (`faster-whisper`, modelo `medium`, espanol). |
| Cerebro | `src/brain/` | Interpreta el texto: acciones directas, entidades conocidas o consulta al LLM `llama3` en Ollama. |
| Herramientas | `src/tools/` | Ejecuta la accion elegida (`[CMD: nombre(args)]`) y aporta contexto del sistema. |
| Manos | `src/hands/` | Acciones reales: aplicaciones, ventanas, teclado, raton, calibracion, inventario del equipo, planificador. |
| Ojos | `src/eyes/` | Capturas de pantalla y vision con `qwen3-vl` en Ollama. |
| Memoria | `src/memory/` | Conversaciones, catalogo de entidades y aplicaciones, preferencias, prediccion. |
| Boca | `src/mouth/` | Sintesis de voz local con Kokoro (ONNX). |
| Nucleo | `src/core/` | Configuracion, sistema de logs y modelos compartidos. |
| Escritorio | `src/desktop/` | Monitores, ventanas y capturas de pantalla. |
| Automejora | `src/automejora/` | El ciclo de la orden "jarvis mejorate ..." (seccion 5.5). |
| Experimental | `src/experimental/` | Modulos que el flujo normal no usa (monitorizacion, aprendizaje, logs avanzados). |

Una orden sigue uno de estos dos caminos, y los dos acaban en el mismo registro de acciones:

- **Comando:** texto -> `Brain` (o un alias) -> `[CMD: accion]` -> `UnifiedExecutor` -> `ActionRegistry` -> accion.
- **Objetivo** (abrir o cerrar una aplicacion, ir a una pagina o a un canal): texto -> `Goal` -> `Planner` -> plan -> `Executor` -> accion registrada -> comprobacion en el sistema -> replanificacion si hace falta.

Modelos externos que necesita:

| Modelo | Para que | Donde |
|---|---|---|
| `llama3` | Interpretar ordenes | Ollama |
| `qwen3-vl:8b-instruct` | Vision y calibracion | Ollama |
| `qwen3-vl:8b` (variante con razonamiento) | Solo la `Vision` ligera de `vision_only.py` (respaldo) | Ollama |
| Whisper `medium` | Voz a texto | Cache de Hugging Face (se descarga al primer uso) |
| Kokoro ONNX + voces | Texto a voz | `models/` (Git LFS) |
| OmniParser V2 `icon_detect_v3` | Calibracion visual (opcional) | Cache de Hugging Face |
| PaddleOCR PP-OCRv5 | Leer textos al calibrar (opcional) | `~/.paddlex/official_models` |

## 2. Como funciona hoy (`main.py`)

`python main.py` es el unico punto de entrada. Opciones:

| Opcion | Que hace |
|---|---|
| `--texto` | Las ordenes se escriben en la consola en vez de decirse. No usa el microfono ni carga Whisper. |
| `--sin-inventario` | No lanza el primer escaneo del disco. |

Se puede lanzar desde cualquier carpeta: `main()` se cambia a la raiz del proyecto.

### Al cargar el fichero

1. `src/core/startup_check.py` comprueba lo primero el Python (3.14 o superior) y el sistema (Windows o macOS). Si no valen, o si falta un paquete imprescindible, sale con una frase que dice que falta y como instalarlo, no con una traza.
2. Importa automejora, cerebro, oido, ejecutor, memoria y configuracion. La boca se importa aparte: si falla, JARVIS responde por escrito.
3. Activa el modo DPI en Windows.

### Inicio (`_arrancar`)

1. `setup_logging()`: la consola ensena los avisos y siempre la conversacion; todo se guarda en `logs/jarvis.log` (seccion 11).
2. **Ollama** (`_preparar_ollama`, con `src/core/ollama_server.py`): si el servidor no responde y la direccion es local, arranca `ollama serve` y lo cierra al salir; si ya estaba en marcha, lo reutiliza. Si no se puede, avisa y sigue.
3. Crea `Ear()` (salvo con `--texto`), `Brain(model="llama3")`, el ejecutor (`get_executor()`) y `Memory()`.
4. Conecta el ejecutor: la puerta de preflight (`set_preflight_gate`), el observador de lo aprendido (`set_outcome_observer`, seccion 9) y el cerebro con los objetivos (`brain.goal_runner`).
5. **Primer inventario del equipo:** si este ordenador no tiene ningun escaneo correcto en `data/system_inventory.sqlite3`, lanza en segundo plano el de sus discos locales. Despues registra las aplicaciones encontradas.
6. Crea la boca y elige la voz.
7. **Que falta en este equipo:** `collect_startup_findings` mira sistema, Ollama y sus modelos, microfono, Whisper, voz, permisos y capacidades del escritorio. De cada cosa que falta deja un aviso con lo que hay que hacer y lo que se pierde, y JARVIS arranca en modo degradado.
8. Si el usuario activo el perfil de uso, empieza a medirlo (seccion 9).

### Bucle principal (`_bucle` y `_responder`)

```
frase = escuchar()              (microfono, o teclado con --texto)
  |
  |-- "cambia la voz a X"          -> mouth.set_voice(X)
  |-- hay una pregunta pendiente   -> brain.think(frase): la frase es la respuesta
  |-- "jarvis mejorate <que>"      -> ciclo de automejora (seccion 5.5)
  |-- alias conocido               -> [CMD: alias] -> ejecutar
  |-- accion muy parecida          -> preguntar "Quieres ejecutar X?" -> si -> ejecutar y aprender el alias
  '-- si no                        -> brain.think(frase)
                                |-- un objetivo ("abre X", "cierra X", "pon a Y")
                                |     -> UnifiedExecutor.execute_goal: plan, ejecucion y comprobacion
                                |     -> texto con lo que ha pasado (o la pregunta que queda pendiente)
                                |-- "[CMD: accion(...)]"    -> ejecutar con UnifiedExecutor
                                |     '-- la accion pregunta -> se dice la pregunta y queda pendiente
                                '-- texto normal             -> se dice tal cual
  -> save_learned()               (lo aprendido, si ha cambiado)
  -> hablar(respuesta)            (y siempre queda en la consola)
  -> memory.save_conversation(frase, respuesta)
```

- No hace falta decir "Jarvis" antes de cada orden.
- Un alias solo se usa si lleva a una accion que se puede ejecutar (`UnifiedExecutor.get_command_info`); si no, la frase sigue su camino normal. Un comando sin argumentos que decide el cerebro y sale bien se aprende como alias de esa frase. Que ha salido bien lo dice el resultado de la accion (`UnifiedExecutor.last_outcome`), no el texto que se va a decir.
- La sugerencia sale de `UnifiedExecutor.get_command_suggestions` y solo se pregunta si llega al umbral de `config.json` (`predictive.prediction_threshold`, 0.8) y `predictive.enabled` es verdadero. La respuesta se acepta por palabras completas (`is_affirmative`).
- Con una pregunta pendiente en el canal de aclaracion no se consultan aliases ni sugerencias, y ni esa respuesta, ni una orden que acaba en pregunta, ni un comando con argumentos se guardan como alias.
- `UnifiedExecutor` admite argumentos sin comillas (`open_application(Bloc de notas)`), posicionales y con nombre (`accion({'app_name': 'X'})`); cualquier otra cosa se rechaza.
- Si el microfono no esta disponible (`Ear.last_audio_status`), el bucle avisa con las instrucciones y con la opcion `--texto`, y espera 5 s antes de reintentar.
- Cuando `Brain` detecta un objetivo lo entrega a `UnifiedExecutor.execute_goal`: se planifica, se ejecuta y se comprueba en el sistema, y el cerebro devuelve lo que hay que decir, nunca un comando, para que la orden no se ejecute dos veces. Solo si no se llego a planificar nada devuelve el comando directo de la accion registrada (`[CMD: open_application('X')]`, `[CMD: navigate_to_url({'url': ...})]`).
- `Ctrl+C` (o el fin de la entrada con `--texto`) apaga JARVIS.

## 3. Instalacion y arranque

### Requisitos

- **Python 3.14 o superior.** Con otro, el instalador y `main.py` lo dicen y no siguen.
- **Windows 10/11 o macOS** (ver seccion 12 para lo que esta comprobado en cada uno).
- **Ollama** con `llama3`, `qwen3-vl:8b` y `qwen3-vl:8b-instruct`. Si el servidor no esta en marcha, JARVIS (y la sesion de tests que lo necesite) arranca `ollama serve` y lo cierra al terminar.
- **El modelo de voz** de `models/onnx/` va con Git LFS. Si el clon se hizo sin el, hay un puntero de 134 bytes en su lugar y el instalador descarga el modelo de Hugging Face, que es el mismo fichero. Mientras no este, el arranque lo avisa y JARVIS habla con la voz del sistema.
- No hace falta GPU. No hay una cifra medida de RAM ni de disco.

### Instalar dependencias

| Sistema | Comando |
|---|---|
| Windows | `docs\requirements\jarvis_requirements.bat` |
| macOS | `docs/requirements/jarvis_requirements.command` (doble clic o `bash`) |

Ambos lanzan `docs/requirements/install_jarvis.py`, que:

1. Comprueba Python. En macOS crea `.venv` en la raiz, porque el Python de Homebrew no permite instalar paquetes de forma global. En Windows instala en el Python con el que se lanza, salvo con `--venv`. Un `.venv` a medias se rehace.
2. Instala torch (con CUDA si hay GPU NVIDIA en Windows) y `docs/requirements/requirements.txt`. Los paquetes de cada sistema se filtran con marcadores `sys_platform`.
3. Comprueba que cada modulo se importa. **Imprescindibles** son los que `main.py` carga sin condiciones: `numpy`, `Pillow`, `psutil` y `ollama`, y en Windows tambien `pyautogui` y `pygetwindow`; si falta uno es un error. Si falta cualquier otro es un aviso que dice que se pierde.
4. Instala y arranca Ollama, descarga los tres modelos, precarga Whisper `medium` y los pesos de OmniParser y comprueba el modelo de voz.
5. En macOS dice que permisos hay que conceder.

Solo dice como arrancar JARVIS si no ha quedado ningun error. Se puede repetir: no toca `data/`.

Opciones: `--si` (responde que si a todo), `--sin-modelos`, `--sin-gpu`, `--venv` y `--cuda cuXXX`.

### Arrancar

En Windows:

```bash
python main.py
```

En macOS:

```bash
.venv/bin/python main.py
```

Sin microfono, o para probar escribiendo:

```bash
python main.py --texto
```

## 4. Estructura del proyecto

```
JARVIS/
  main.py                    Punto de entrada (seccion 2)
  prueba_global.bat/.command Prueba global: doble clic y lo hace todo sola (README_TESTS)
  config/                    config.json y command_aliases.json (README_DATA)
  data/                      Datos locales y personales (README_DATA)
  models/                    Modelo de voz Kokoro (Git LFS) y voces
  logs/                      jarvis.log (se crea solo; rota a 5 MB)
  docs/
    readme/                  README.md, README_DATA.md y README_TESTS.md
    requirements/            requirements.txt e instaladores (install_jarvis.py, .bat, .command)
  mejora/                    Roadmap, reglas y registros del proceso de desarrollo
  memoria/                   Una nota antigua de src/hands/planner/optimization_config.py
  scripts/                   Herramientas que se lanzan a mano (abajo)
  src/
    core/                    Configuracion, logs y modelos comunes (secciones 10 y 11)
    desktop/                 Monitores, ventanas y capturas (seccion 10)
    brain/  ear/  mouth/     Cerebro, oido y boca (seccion 5)
    tools/                   Ejecutor de comandos, ficheros, ayuda, perfil de uso y contexto (seccion 5)
    automejora/              Ciclo de "jarvis mejorate" (seccion 5)
    eyes/                    (seccion 6)
      capture/               Captura de pantalla y estado observable
      vision/                Vision con Qwen3-VL y OpenCV
      detection/             Fusion de detectores de interfaz
    hands/                   (seccion 7)
      apps/                  Catalogo, preflight, clasificacion, descubrimiento (y windows/)
      inventory/             Inventario de ficheros del equipo (SQLite)
      calibration/           Calibracion y coordenadas
      detection/             UI Automation, OmniParser, OCR, validacion de evidencia
      input/                 Teclado y raton
      actions/               Registro de acciones y ejecutor de planes
      browsers/              Chrome, Edge y Firefox
      planner/               Planificacion (seccion 8)
    memory/                  Memoria (seccion 9)
    experimental/            Modulos sin uso en el flujo normal (seccion 10)
  tests/                     Misma estructura que src/ (README_TESTS)
```

Reglas de organizacion:

- Cada modulo vive en el subpaquete de su responsabilidad. No hay carpetas genericas tipo `utils/`.
- Los imports son siempre absolutos con prefijo `src.` (por ejemplo `from src.hands.apps.applications_core import get_application_manager`).
- Nada del flujo normal importa `src.experimental`.
- `tests/` replica la estructura de `src/`. Ademas estan `tests/deployment/` (arranque e instalacion en un equipo nuevo) y `tests/scripts/`.
- Un fichero de datos se escribe siempre con `src/core/atomic_write.py`: o queda entero o queda el que habia. Uno que no se puede leer se aparta con otro nombre (`.corrupto-<fecha>`) antes de escribir encima.

Herramientas de `scripts/`:

| Fichero | Que hace |
|---|---|
| `inventario_proyecto.py` | Lista los ficheros del proyecto en este equipo (tamano, fecha, sha256), guarda el detalle fuera del proyecto y ensena un resumen sin nombres de ficheros de datos. `--comparar` dice que ha cambiado. Solo lee. |
| `datos_portables.py` | Busca datos de un equipo (rutas de usuario, `machine_id`, PID...) en los ficheros de `config/` y `data/` que viajan por git. Codigo 1 si encuentra algo. Solo lee. |
| `medir_planificacion.py` | Mide cuanto tarda el planificador, sin ejecutar acciones. |
| `medir_corpus_voz.py`, `registrar_candidatos_inventario.py`, `diagnostico_calibracion_windows.py`, `bbdd_github.py` | Precision de la voz, aplicaciones del ultimo escaneo, estado de la calibracion y copia de la base de inventario (README_DATA y README_TESTS). |
| `prueba_global.py` | La prueba global, que no pregunta nada (README_TESTS, seccion 16). Se abre con `prueba_global.bat` o `prueba_global.command`. |
| `probar_voz.py` | JARVIS dice unas frases y las transcribe el mismo, sin altavoces ni microfono: dice si se entiende lo que habla y si entiende las ordenes. |
| `probar_microfono.py` | Pide que digas una orden por el microfono y ensena que ha oido y que ha entendido, sin ejecutarla ni guardar el sonido. |
| `cerrar_unidad_windows.ps1` | Lo lanza `cerrar_unidad.bat`: pasa las pruebas en Windows y sube los resultados. |

## 5. Cerebro, oido, boca y herramientas

### 5.1 Cerebro (`src/brain/`)

#### `llm.py` - clase `Brain`

Convierte lo que dice el usuario en una accion (`[CMD: nombre]`) o en un objetivo (`Goal`).

- `Brain(model="llama3")`. Al crearse prepara el resolutor de entidades, el gestor de precondiciones, la integracion HTN y el integrador de aplicaciones.
- `think(texto)` -> respuesta en texto. Es lo que usa `main.py`. Llama a `interpret_intent` y:
  - antes de interpretar, `_before_interpreting`: si una accion dejo una pregunta pendiente en el canal de aclaracion, la frase es su respuesta (`_clarification_step` devuelve el comando con el que se repite la accion, la pregunta otra vez o "no hago nada"); despues, la comprension robusta de voz si esta activada;
  - si es una accion, devuelve `[CMD: accion]` o, con parametros, `[CMD: accion({'app_name': 'X', ...})]` (`_command_text`; los `None` se omiten);
  - si es un objetivo, `_goal_reply`: con `goal_runner` (lo pone `main.py`) el objetivo se planifica y se ejecuta ya y se devuelve lo que el runner dice, pasado por `_perception_only` (nunca lleva `[CMD:`); si el runner no llego a hacer nada (None) o no hay runner, se devuelve el comando directo de `_goal_command`: `[CMD: open_application('Nombre')]`, `[CMD: close_application('Nombre')]` o `[CMD: navigate_to_url({'url': ...})]` (solo con una direccion http(s) valida). Si el runner falla a mitad no se repite por el comando directo. Y si tampoco hay comando, dice que eso todavia no lo sabe hacer;
  - si la frase no es una orden, dice lo que ha contestado el modelo (`_free_reply`, sin comandos); si el modelo falla, dice que Ollama no responde; y si lo que llega no es una frase, "No entendi tu solicitud...".
- `interpret_intent(texto)` -> diccionario con `type` (`action`, `goal` o `unknown`). Orden:
  1. **Accion directa por patron:** "calibrar chrome/edge/firefox" -> `calibrar_chrome`... ; "calibrar aplicaciones/programas/todo" -> `calibrar_aplicaciones`; "calibra X a fondo" -> `calibrar_aplicacion_profunda` (exploracion en profundidad de una aplicacion).
  2. **Entidad conocida:** con `EntityResolver` (streamer -> `navigate_stream`, plataforma -> `navigate`, aplicacion -> `open_application`/`close_application`).
     Con `goal_runner`, al abrir una aplicacion la frase puede llevar restricciones: "en la pantalla 2" / "en el monitor dos" (`monitor=2`) y "maximizada" (`window=maximized`), que van en `Goal.constraints` (`_goal_constraints`). Dos pantallas distintas en la misma frase, o una restriccion al cerrar, las decide el modelo. Sin runner esas frases las decide el modelo, como antes.
  3. **LLM en modo planificacion:** pide JSON con un objetivo o una accion.
  4. **LLM en modo heredado.**
  5. Desconocido.
- `generate_response(texto)`: llamada a Ollama (temperatura 0.7). El mensaje de sistema incluye las entidades de dominio, las acciones disponibles con los nombres de sus parametros (`ActionRegistry.get_actions_for_llama()`), el contexto del sistema (`src/tools/os_info.py`) y la fecha y la hora, y pide un contexto de `CONTEXT_TOKENS` (8192): con el corto de algunas versiones de Ollama las instrucciones se cortaban sin avisar. Para buscar en internet le dice que use `navigate_to_url` con Google. No envia historial: cada llamada empieza de cero. Cada llamada al modelo tiene un limite (`timeout.ollama_call`, 120 s): un Ollama colgado se convierte en un error y no deja el bucle parado.
- `ACTION_ALIASES` traduce nombres que inventa el LLM (`open_chrome` -> `abrir_chrome`, `calibrate_chrome` -> `calibrar_chrome`...).
- Sin uso desde `main.py`: `process_intent_to_execution` y `process_with_htn` (via HTN, con `TaskExecutor`), `Brain.execute_goal`, y `think_with_image`/`analyze_image` (codigo sin uso).
- Guarda cada interaccion en `data/memory/conversational_memory.json` y la ultima intencion en `world_state.json`.

#### `clarification.py` - canal unico de aclaracion y confirmacion

`get_clarification_channel()` -> `ClarificationChannel`: una sola solicitud pendiente a la vez, con caducidad (60 s desde que se termina de decir la pregunta: `restart_clock()`) y dos intentos. No habla, no escucha y no ejecuta: guarda la pregunta y devuelve con que reanudar.

- `interpret_answer` entiende por palabras completas: aceptar (si, claro, ok, vale, dale, hazlo; "sigue" no es "si"), rechazar, cancelar, elegir un candidato por nombre o por ordinal (hasta el quinto), "no, Spotify" (en una aclaracion elige Spotify; en una confirmacion es una `correction` con lo que propone el usuario; "no quiero Spotify" y "ninguno de los dos" no eligen), silencio, respuesta ambigua y peticion nueva, que descarta la pregunta: 4 palabras o mas sin vocabulario de respuesta, o una orden corta que empieza por un verbo de `ORDER_VERBS` ("abre chrome"). "No, mejor abre Chrome" descarta la pregunta y atiende "abre Chrome": `main.py` lo mira antes que nada con `take_new_order`, y la orden sigue el camino de cualquier otra.
- `is_affirmative(texto)` es la comprobacion que usa `main.py` para aceptar una sugerencia.
- **Confirmacion de acciones destructivas:** las acciones registradas con la etiqueta `destructive` (`close_application`, `close_window`, `cerrar_chrome`, `overwrite_text_file`, `borrar_perfil_de_uso`) no se ejecutan a la primera: `UnifiedExecutor.process_and_execute` deja la pregunta en el canal y la dice. Al aceptar, el `Brain` repite el comando y esa unica ejecucion pasa (`consume_confirmation(clave)`); repetir la accion vuelve a preguntar, y una aceptacion caduca a los 60 s. En la pregunta los parametros van recortados a 60 letras. Un objetivo pregunta igual: `UnifiedExecutor.execute_goal` pasa a `Executor.execute_goal(confirm=...)` la misma comprobacion por cada paso del plan, y al aceptar se repite ese paso por el comando directo. Llamado sin `confirm` (desde codigo) y la via HTN ejecutan sin preguntar.
- Quien pregunta: `ask_after_action` deja la solicitud cuando una accion pregunta en su resultado (`question` + `candidates`, o `needs_text_permission`) o falla con un error estructurado que pide aclaracion (`OperationError.needs_clarification` con candidatos, por ejemplo una aplicacion ambigua). Lo llama `UnifiedExecutor.process_and_execute`, que entonces dice la pregunta.
- Si el resultado de una accion dice que hace falta calibrar (`needs_calibration`, de `activar_elemento_aplicacion`), se ofrece calibrar a fondo esa aplicacion: al aceptar se ejecuta `calibrar_aplicacion_profunda`.
- La comprension de voz (`voice_understanding.py`, desactivada por defecto en `config.json`) usa el mismo canal para sus dudas de transcripcion. Aplica las correcciones sobre la frase original (`apply_replacements`: lo que no se corrige conserva su forma), aprende la forma oida cuando el usuario elige o corrige, y vuelve a pasar la frase reanudada por la cadena para preguntar una segunda duda si la hay.

#### `htn_integration.py` - puente con HTN

`get_htn_integration()` -> `HTNBrainIntegration`:

- `create_and_execute_htn_goal(texto)`: crea un `Goal` por palabras clave (calibrar, abrir chrome/youtube, navegar, buscar).
- `process_goal_through_htn(goal, estado)` -> `HTNIntegrationResult`: lo descompone con `HTNManager` y lo ejecuta con `TaskExecutor`.

Solo lo usa `Brain` en metodos que `main.py` no llama.

### 5.2 Oido (`src/ear/`)

`Ear()` (`listener.py`) y `listen()`, que espera hasta oir una frase y devuelve el texto, o `None` si el microfono no esta disponible. El modelo, el idioma y los demas ajustes salen de la seccion `asr` de `config/config.json` y, si falta, de los valores por defecto de `asr_config.py` (`medium`, CPU `int8`, espanol, `beam_size=5`, sin filtro VAD).

**Como escucha:**

1. Abre el microfono a 16 kHz, mono, en bloques de 30 ms.
2. La primera vez mide el ruido de fondo durante 20 bloques: umbral = mediana de energia x 3, entre 0.01 y 0.03. Se conserva para toda la sesion, salvo que no llegara audio: entonces se repite.
3. Espera a que la energia supere el umbral.
4. Graba hasta 0,8 s de silencio o 10 s en total, medidos con el reloj.
5. Transcribe con `faster-whisper`. La ayuda que recibe Whisper (`initial_prompt`) es el vocabulario del equipo (`vocabulary.py`): verbos, aplicaciones del catalogo (las que mas se usan, primero) y monitores.

**Lo que rodea a la transcripcion:** `transcription.py` guarda la confianza por palabra, `correction.py` corrige nombres mal oidos comparandolos con el vocabulario (con `rapidfuzz` o, sin el, `difflib`; entre dos parecidos favorece el que mas se usa) y `learned_corrections.py` recuerda en `data/ear/` las que el usuario ha confirmado. Los aplica `src/brain/voice_understanding.py`, desactivado por defecto (`voice_understanding.enabled`).

**Limitaciones:**

- Si Whisper no carga, la transcripcion devuelve `success=False` con un error; nunca inventa texto. El arranque avisa.
- Hablar mientras se mide el ruido sube el umbral, como mucho hasta 0.03.
- El primer bloque de audio de cada frase se pierde.

**Si el microfono desaparece o se deniega el permiso,** `listen()` devuelve `None`, el bucle avisa y espera, y cada nueva comprobacion reinicia PortAudio para ver los dispositivos conectados despues. Solo se da por seguro un permiso concedido; en macOS, mientras no se ha contestado al aviso, se vuelve a mirar en cada espera.

Funciona en Windows y en macOS (`sounddevice`); en macOS hace falta el permiso de microfono.

### 5.3 Boca (`src/mouth/speaker.py`)

`Mouth()`:

- `speak(texto)`: sintetiza, reproduce y espera a que termine. Un texto largo se dice por trozos de hasta 350 letras cortados por frases (`split_for_speech`), porque el modelo admite 510 fonemas por sintesis.
- `speak_async(texto)`, `get_available_voices()`, `set_voice(id)` (cambia la voz y la guarda en `data/voice_preference.json`), `get_current_voice()`.

**Como habla:**

1. Usa Kokoro (`models/onnx/model_fp16.onnx`) con la voz elegida (`models/voices/<id>.bin`; `e*` son las espanolas: `ef_dora`, `em_alex`, `em_santa`).
2. Pasa las cifras a palabras y cada grafia del espanol a su sonido (`spelling.py`: el vocabulario del modelo no tiene numeros y lo que no conoce lo descarta). Son reglas de ortografia, sin acentos ni excepciones.
3. Genera audio a 24 kHz en un WAV temporal, lo reproduce con lo que trae el sistema (`winsound` en Windows, `afplay` en macOS) y lo borra siempre.
4. Si el modelo ONNX no carga (por ejemplo, si `models/onnx/` solo tiene el puntero de Git LFS), usa `pyttsx3` con la voz del sistema. Si tampoco, `main.py` responde por escrito.

### 5.4 Herramientas (`src/tools/`)

| Fichero | Que hace |
|---|---|
| `executor.py` | `UnifiedExecutor` (`get_executor()`), el ejecutor que usa `main.py`. `process_and_execute(respuesta)` busca el primer `[CMD: nombre(args)]`, convierte los argumentos segun los parametros de la accion y la ejecuta con `src/hands/actions/action_registry.py`. Devuelve lo que se va a decir: el mensaje de la accion, un mensaje "Error en la ejecucion: motivo" o nada si la accion salio bien sin texto (nunca "True"). El resultado de verdad queda en `last_outcome` (`command`, `success`, `result`), decidido con `normalize_action_result`; los efectos de una accion solo se anotan si salio bien. Un comando `abrir_<aplicacion>` o `cerrar_<aplicacion>` que nadie registra (los de `config/command_aliases.json`) es `open_application`/`close_application` sobre esa entrada del catalogo (`resolve_command`). Tambien: `execute_action`, `can_execute`, `get_command_suggestions(texto)` (hasta 5, por subcadena), historial de comandos. Guarda en `state` los hechos que dejan las acciones ya ejecutadas (sus efectos declarados, solo tras una ejecucion verificada) y comprueba contra ellos las precondiciones declaradas de la accion siguiente; si falta alguna no la ejecuta y dice cual. No es una observacion del sistema: solo lo que JARVIS ha hecho en la sesion. **Objetivos:** `execute_goal(goal)` es lo que `main.py` da al cerebro como `goal_runner`: llama a `Executor.execute_goal` (plan, ejecucion, comprobacion contra el sistema) y traduce el resultado a lo que se dice: el mensaje del ultimo paso o "Hecho: ..."; "Ya estaba hecho: ..."; la pregunta de confirmacion o de aclaracion (queda pendiente en el canal); "No puedo ... todavia: falta ..." u ofrecer calibrar; "He hecho N de M pasos y despues ha fallado: motivo"; "He hecho los pasos, pero el sistema no muestra que se haya cumplido"; o "Error en la ejecucion: motivo". Devuelve None solo si no se planifico ni ejecuto nada. Anota en `state` los efectos de los pasos que salieron bien. Un comando que falla dice siempre el error, no el texto que lo acompanaba. |
| `os_info.py` | Contexto del sistema para el LLM: CPU, RAM, disco, bateria, programas con ventana abierta y programa activo (`get_jarvis_system_context()`), nunca los titulos: los pone cualquiera, por ejemplo una web, y el modelo los leeria como instrucciones. Se leen por el contrato de escritorio, igual en Windows y en macOS. |
| `registry.py` | Reexporta el unico registro de acciones (`src/hands/actions/action_registry.py`) con los nombres que exporta `src.tools`: `ActionInfo`, `ActionRegistry`, `ActionType`, `get_action_registry`, `register_action`, `get_action`, `get_available_actions`. |
| `files.py` | Acciones `read_text_file(path)`, `write_text_file(path, content)` y `overwrite_text_file(path, content)`. Solo dentro de `allowed_roots()` (la carpeta `data/`), juzgando la ruta real: un `..` o un enlace simbolico que salgan se rechazan. UTF-8, lectura de hasta 1 MB, escritura atomica (temporal en la misma carpeta y reemplazo). `write_text_file` nunca pisa un fichero; `overwrite_text_file` es destructiva y el flujo de voz la confirma. El planificador no las ve. |
| `help.py` | Accion `get_available_commands`: lo que se le puede pedir, para "que puedes hacer". |
| `usage.py` | Lo que se aprende de cada accion y como lo controla el usuario. `record_action_outcome` es el observador que `main.py` pone en el registro; `save_learned()` lo guarda. Acciones `activar_perfil_de_uso`, `desactivar_perfil_de_uso`, `consultar_perfil_de_uso` y `borrar_perfil_de_uso` (destructiva), con frases propias en los aliases ("activa el perfil de uso", "que aplicaciones uso mas"...). Ver seccion 9. |

### 5.5 Automejora (`src/automejora/`)

El ciclo de la orden "jarvis mejorate <explicacion>". Solo lo arranca esa frase, que tiene que empezar exactamente por esas dos palabras: no es una accion registrada, asi que ni el modelo, ni un alias ni una sugerencia pueden lanzarlo. Mientras dura, JARVIS no hace otra cosa.

1. **Confirmar** (`orden.py`, `ciclo.py`): hace falta una explicacion de tres palabras o mas y un "si", sabiendo que se envia documentacion del proyecto a OpenAI, que se cambian ficheros y que unidad se trabaja. Con una hoja activa en el puntero la mejora se hace como esa hoja, y se cierra si sus tests pasan; sin ella se anade una fase nueva al final del roadmap. De lo que se dicta se quitan las rutas personales y las claves.
2. **Solicitud** (`solicitud.py`): la explicacion, el puntero de `mejora/prompt_mejoraActual.txt`, la rama activa del roadmap, las reglas, la lista de ficheros `.py` y el README, dentro de un presupuesto de tokens. Nada de `data/`, logs ni registros; todo pasa por la redaccion de datos sensibles.
3. **Propuesta** (`proveedor.py`, `paquete.py`): la API de OpenAI devuelve un paquete de prompts en JSON. Se valida entero (rutas dentro del proyecto, zonas protegidas, puntero, tipos); un solo motivo de rechazo lo cancela. Un prompt que puede tocar algo fuera de `docs/` y `config/` tiene que traer tests que existan o que cree el.
4. **Trabajo** (`workspace.py`, `asistente.py`): cada prompt lo ejecuta el asistente de VS Code, en una instancia con perfil propio, sobre una copia del proyecto en la carpeta temporal. La extension se audita cada vez que se abre y tiene que ser la unica instalada en la carpeta aislada. Lo que ha cambiado se sabe comparando sha256.
5. **Incorporar:** solo pasan al proyecto los ficheros autorizados de un prompt cuyos tests han salido bien (con todos saltados no vale), si siguen siendo los que se probaron y nadie ha editado esos mismos ficheros mientras tanto. Los borrados, los instaladores, las dependencias y los controles de la propia automejora se preguntan. Queda copia en `data/automejora/<operacion>/` y, si algo falla, vuelta atras sin pisar lo que se haya editado despues.
6. **Cierre** (`puntero.py`, `roadmap.py`): registro en `mejora/` y puntero a la hoja siguiente. Una hoja que pide evidencia real queda `NO VERIFICADA` y `BLOQUEADA`.

La operacion se guarda despues de cada paso (`operacion.py`): si se corta o se bloquea, la misma orden ofrece continuarla, y el prompt que quedo a medias se envia otra vez desde una copia limpia. Cancelarla pide su propio "si"; cualquier otra respuesta la deja como estaba.

**Para usarlo hace falta:** la variable de entorno `OPENAI_API_KEY` (nunca se guarda en ficheros ni en el log; en macOS, no en `~/.zshrc`, porque la terminal del asistente tambien lo lee), el modelo en `config/automejora.json` y, en ese mismo fichero, la version y la huella de la extension de VS Code que se ha revisado. Sin eso lo dice y no hace nada.

**No comprobado:** la llamada real a OpenAI y el manejo real de VS Code. Todo lo demas tiene pruebas con dobles.

## 6. Ojos: captura y vision (`src/eyes/`)

`from src.eyes import Vision, ScreenCapture, get_screen_capture` exporta la `Vision` ligera (`vision_only.py`) y la captura de `screen_capture.py`.

| Fichero | Que hace |
|---|---|
| `vision/vision.py` | `Vision(model=DEFAULT_VISION_MODEL)` (`qwen3-vl:8b-instruct`), la vision completa. `detect_ui_elements(imagen)` -> `VisionResponse` con elementos; `analyze_image(imagen, prompt)` -> JSON (la usa el calibrador universal); `verify_element_visibility` (un fallo de deteccion devuelve `success=False` con el error, no "no encontrado"), `verify_action_result`, `detect_application_state` (si no hay certeza devuelve cerrada, nunca abierta), `interpret_element_semantics(imagen, recorte)`, `analyze_screen_for_world_state()`. Llama a Ollama con salida JSON, `think=False`, temperatura 0 y `keep_alive` de 5 minutos. `VisionOpenCVProcessor` ofrece recortes, normalizacion, deteccion de cambios y ajuste de bordes; OpenCV solo da pistas de geometria, nunca decide si algo es interactivo. |
| `vision/vision_only.py` | `Vision` ligera (`analyze_image`, `verify_action_result`, `detect_application_state`). Siempre captura el monitor 1. |
| `capture/screen_capture.py` | `ScreenCapture` (`get_screen_capture()`): `capture_monitor(n)` (PNG en la carpeta temporal del sistema; lo borra quien lo pide), `capture_region`, `capture_active_window`. Ademas, preparado para captura continua y solo usado por tests: `MssCapture`, `DXcamCapture` (solo Windows, con paso automatico a mss) y `AdaptiveCapture` (2 imagenes por segundo en reposo, rafagas de 15 cuando hay cambios, buffer de 8). |
| `capture/screen.py` | Modulo heredado. Lo que se usa son sus clases de datos: `ApplicationState`, `ApplicationInfo`, `WorldState` y las funciones de comparacion entre estado declarado y observado. Tiene otra `ScreenCapture` duplicada que nadie usa. |
| `detection/visual_ui_detector_fusion.py` | `VisualUIDetectorFusion().fuse(candidatos)` -> `FusionResult`: une los candidatos de UI Automation, OmniParser, PaddleOCR, OpenCV y Qwen3-VL sin duplicar elementos, conservando la evidencia de cada fuente y sus desacuerdos. La prioridad es UIA > Qwen3-VL > OmniParser > PaddleOCR > OpenCV. Nunca marca algo como interactivo solo por su forma. La usa el pipeline de calibracion. |

Hay dos nombres de modelo en uso: `qwen3-vl:8b-instruct` (`DEFAULT_VISION_MODEL` de `vision.py`, calibrador universal, manifiesto de detectores y `app_utils`) y `qwen3-vl:8b` (solo la `Vision` ligera de `vision_only.py`). `qwen3-vl:8b` es la variante con razonamiento: gasta la salida en `message.thinking` y deja `message.content` vacio, por eso no se usa para respuestas JSON.

Envio de imagenes a Qwen3-VL (`Vision._chat_json`, comun a todos los metodos de `vision.py`):

- Qwen3-VL usa un token visual por bloque de 32x32 pixeles. Una imagen de mas de `MODEL_IMAGE_MAX_PIXELS` (1920x1080) se reduce conservando la proporcion y se envia como PNG en memoria; las mas pequenas se envian por ruta. Una captura 4K completa (unos 8000 tokens) desbordaria el contexto de 8192.
- Si los tokens visuales estimados, el prompt y `num_predict` no caben en `num_ctx`, se usa el multiplo de 1024 suficiente.
- Con `timeout` (segundos; `analyze_image(..., timeout=, num_predict=)` lo pasa a `_chat_json`), la respuesta se lee en streaming y, al agotarse, se corta la conexion (Ollama deja de generar) y se devuelve lo recibido con `done_reason="timeout"`; sin `timeout`, una sola llamada con un limite de 600 s (`DEFAULT_CHAT_SECONDS`).
- `last_chat_info` guarda el tamano original y el enviado, `num_ctx`, `done_reason` y la longitud del contenido y del razonamiento. Una salida cortada (`done_reason=length`) o un contenido vacio con razonamiento se registran como aviso.

`detect_ui_elements(imagen, application=None, refine_with_opencv=False)`:

- Pide hasta `DETECTION_MAX_ELEMENTS` (60) elementos con `name`, `type`, `text`, `bbox`, `interactive` y `confidence`, con `bbox` en coordenadas normalizadas 0..1000 de la imagen completa (el formato de Qwen3-VL). El esquema JSON limita la lista con `maxItems`.
- Convierte cada caja a pixeles de la imagen original y calcula el centro; `bbox` y `center` del resultado estan siempre en pixeles de la imagen analizada, aunque al modelo se le haya enviado una copia reducida.
- Descarta cajas que no tengan 4 numeros, salgan de 0..1000, esten invertidas o queden sin area, y elementos repetidos (mismo nombre e IoU >= 0.9).
- Si el JSON llega cortado, recupera los elementos completos de la lista y marca `truncated`.
- `VisionResponse` lleva `elements`, `error` (None si la deteccion se completo, aunque no haya elementos), `image_size`, `model_image_size`, `discarded` y `truncated`. Imagen ilegible, error de Ollama, respuesta vacia o no interpretable dejan `elements` vacio, rellenan `error` y se registran como aviso; nunca se lanza la excepcion.

## 7. Manos: aplicaciones, calibracion y acciones (`src/hands/`)

Es el paquete mas grande. Esta dividido por responsabilidad:

| Subpaquete | Ficheros | Usado en ejecucion normal |
|---|---|---|
| `apps/` | `applications_core.py`, `application_preflight.py`, `application_discovery.py`, `application_launch_classifier.py`, `platform_launch.py`, `launch_windows.py`, `launch_macos.py`, `windows/` | Si, salvo `windows/` |
| `inventory/` | `system_inventory.py`, `system_inventory_storage.py`, `filesystem_observer.py`, `process_tree.py` | El primer escaneo al arrancar y la busqueda de rutas en el preflight |
| `calibration/` | `calibration_manager.py`, `calibration_pipeline.py`, `calibration_profile_storage.py`, `ui_exploration.py`, `coordinate_manager.py`... | Si, al calibrar y al usar lo calibrado |
| `detection/` | `ui_automation_adapter.py`, `omniparser_adapter.py`, `paddleocr_adapter.py`, `detector_manifest.py`, `calibration_quality_gate.py`, `window_evidence_validator.py` | Si, al calibrar (salvo `window_evidence_validator.py`, solo tests) |
| `input/` | `keyboard.py`, `mouse.py` | Si |
| `actions/` | `action_registry.py`, `executor.py`, `action_preflight.py`, `capture_actions.py` | Si: el registro, sus acciones y el `Executor` de planes (para los objetivos) |
| `browsers/` | `chrome/`, `tabs.py`, `edge/`, `firefox/` | `chrome/` y `tabs.py` |
| `planner/` | seccion 8 | Si, para los objetivos |

**Plataforma:** `import src.hands` vale en Windows y en macOS. Lo que es de un solo sistema se carga al usarse (`src/desktop/native_imports.py`) y las ventanas, el raton, el teclado y las capturas van por el contrato de escritorio (`src/desktop/platform_contract.py`), con un adaptador para cada sistema.

### 7.1 `__init__.py`

`src/hands/__init__.py` reexporta `Executor`, `get_action_registry`, `register_action`, `register_module`, `ActionType`, `CalibrationManager`/`get_calibration_manager`, `CoordinateManager`/`get_coordinate_manager`, `get_application_manager`, `get_applications_by_capability`, `register_custom_application` y los modulos `chrome`, `keyboard` y `mouse`. Importar `chrome`, `tabs`, `keyboard`, `mouse` y `capture_actions` registra sus acciones en el `ActionRegistry`.

### 7.2 Aplicaciones (`src/hands/apps/`)

#### `applications_core.py` - catalogo y apertura de aplicaciones

Es la capa que hoy abre y cierra aplicaciones de verdad.

- **`ApplicationManager`** (singleton `get_application_manager()`): al crearse registra Chrome y Spotify de serie y despues carga las entidades `type="application"` del catalogo: las de `data/memory/entities.json` y, por debajo, las del catalogo inicial (seccion 9). Dos entradas de la misma aplicacion suman sus aliases y sus propiedades.
  - `get_application(nombre)`: busca por nombre normalizado (tabla fija es/en: "google chrome" -> `chrome`, "bloc de notas" -> `notepad`, "calculadora" -> `calculator`...), por clave exacta y por alias.
  - `resolve_application(nombre)` -> `ApplicationResolutionResult`: lo anterior mas coincidencia aproximada (`difflib`, umbral 0.7). Marca ambiguedad si otro candidato esta a menos de 0.05 y devuelve hasta 3 alternativas. `open_application` **no** usa esta funcion: un nombre mal escrito da "Aplicacion no encontrada".
  - `register_application(app)`: guarda la aplicacion en el catalogo (`app_<clave>`) y devuelve `True`. Si ya hay una aplicacion con el mismo nombre normalizado devuelve `False` y no la sobrescribe; solo le anade los aliases nuevos que traiga el duplicado y guarda la entidad de la aplicacion original con ellos. Conserva el `created_at` de la entidad guardada y no reescribe `entities.json` si su contenido no cambia, asi que arrancar el gestor (Chrome y Spotify) no modifica el fichero en cada inicio. `register_discovered_application` solo la guarda en memoria.
  - Consultas: `is_application_available`, `is_capability_available`, `is_application_open`, `get_applications_by_type`/`by_capability`, hechos observados frente a datos inferidos.
- **Acciones registradas:**
  - `open_application(nombre)`: el flujo unico de `ApplicationLaunchService.open` (abajo): resuelve el nombre, pasa el preflight, trae al frente su ventana si ya tiene una y si no lanza y comprueba proceso y ventana. Con proceso pero sin ventana (en la bandeja, o en macOS tras cerrarla) abre una. Una aplicacion que no esta en el catalogo se busca en el equipo y se registra. Si no la encuentra lanza `ValueError`; en los demas casos, `RuntimeError` con el motivo (el error estructurado va en `operation_error`).
  - **Paginas web** (entradas con URL y sin programa propio: YouTube, GitHub...; `is_web_page`): se abren por su direccion en el navegador predeterminado. No se dan por comprobadas ni por ya abiertas: el navegador no dice que pagina ensena.
  - `close_application(nombre)`: cierra de forma ordenada las ventanas que el servicio de lanzamiento identifica como suyas (`ApplicationLaunchService.close(nombre, only_owned=False)`), tambien las minimizadas en macOS y las de otro escritorio virtual en Windows, y espera hasta 3 s a que desaparezcan. Si alguna sigue abierta (por ejemplo, un dialogo de guardar) lanza un error y no mata nada. Termina el proceso por nombre (`taskkill /f /im` en Windows, `pkill -ix` en macOS/Linux) cuando no identifica ninguna ventana o cuando, cerradas las ventanas, el proceso sigue vivo (aplicaciones que se quedan en la bandeja; en macOS cerrar la ventana no sale de la aplicacion); si el proceso persiste, lanza un error. Una entrada del catalogo que es una pagina alojada en un navegador (URL y ejecutable de navegador: YouTube, GitHub) nunca termina el proceso del navegador, y tampoco se terminan el del escritorio (Explorador de Windows, Finder) ni Python, que es el propio JARVIS. El Explorador consta como abierto solo si hay una carpeta a la vista: su proceso siempre esta en marcha. Es destructiva: el flujo de voz la confirma.
  - `wait_for_application_state(nombre, estado, timeout=30)`: consulta el estado real (`open`, `closed`, `ready`, `active`) cada 0,25 s hasta que se cumple o vence el tiempo; con otro estado falla.
  - `activate_application(nombre)`: trae al frente la ventana identificada de la aplicacion; sin ventana identificada falla.
  - `navigate_to_url(url, ...)`: solo direcciones `http` o `https` con dominio (`valid_http_url`); cualquier otra (`file:`, `javascript:`, texto suelto) se rechaza antes de abrir nada.
- **Elementos de interfaz en el catalogo:** al guardar una aplicacion solo se escribe el conocimiento de cada elemento (`name`, `type`, `description`, `required_capability`); sus coordenadas, pantalla y datos de calibracion no van a `entities.json`. Al cargar, `_reconstruct_ui_elements` solo admite una lista de objetos con `name` y `type`: otro formato o un elemento incompleto se descarta con un aviso en el log.
- **Modelo de datos:** `ApplicationKnowledge` (nombre, tipo, ejecutable, URL, capacidades, elementos de interfaz, estados, login, politica de calibracion, requisitos de preflight), `ApplicationCapability` (open, close, navigate, search, type, click...), `ApplicationState` (closed, open, active, inactive, loading, ready, error, background), `UIElement`, `ApplicationClassification` (instalada, en ejecucion, registrada, automatizable, localizable).
- **Ventanas:** `verify_target_monitor`, `move_application_to_monitor` y `maximize_or_restore_application`. En Windows usan APIs Win32; fuera de Windows van por el contrato de escritorio (`window_of`, `move_window_to_display`, `maximize_window`, `restore_window`). Las ventanas de una aplicacion las da `ApplicationLaunchService.windows_of(nombre)` (con `include_hidden=True`, tambien las abiertas que no se ven): las que JARVIS abrio y las de los procesos del destino resuelto en este equipo; nunca se identifica una ventana por su titulo, la ventana recordada de una apertura se relee del escritorio (su estado de ahora), no cuentan el escritorio ni la barra de tareas, y una pagina alojada en un navegador no se queda con las ventanas del navegador. Un numero de monitor menor que 1 se rechaza y una ventana de tamano fijo que no se puede maximizar da error. `has_application_window(nombre)` dice si se identifica alguna. El servicio (`_launch_service_for_open`) se conserva mientras no cambien el catalogo ni el preflight, asi que el destino local de cada aplicacion se resuelve una vez por sesion (un fallo pasajero de la resolucion no se recuerda).
#### `application_preflight.py` - validacion antes de abrir

Decide si una aplicacion se puede abrir o calibrar. No la ejecuta.

- `get_application_preflight().check(app_dict)` devuelve un diccionario con `allowed`, `reason`, `blocked_by`, `executable_path`, `requires_elevation`, `confidence`, `availability`. `check_application` devuelve lo mismo como `PreflightResult`.
- `availability` distingue tres casos: `available` (el destino existe en este equipo, aunque otra condicion lo bloquee), `unavailable` (no esta: `executable_not_resolved`, `package_not_verified`, `bundle_not_found`) y `unknown` (no se ha llegado a comprobar: nombre bloqueado, login, recursos, datos invalidos).
- `is_administrative_name(nombre)`: la misma lista de herramientas administrativas, para quien solo tiene el nombre.
- **Orden de comprobaciones** (la primera que falla decide):
  1. Datos validos y nombre no vacio.
  2. Resolucion no ambigua.
  3. Nombre o `app_id` no bloqueados (herramientas administrativas: registro, servicios, firewall, programador de tareas, Hyper-V...; se compara por subcadena, asi que puede haber falsos positivos).
  4. Login requerido y confirmado; recursos disponibles.
  5. Se encuentra el ejecutable real: primero en `shell:AppsFolder` via PowerShell (hasta 10 s), despues en el inventario SQLite (solo `.exe` existentes; nombre exacto con y sin `.exe`; nunca rutas del almacen de componentes `\Windows\WinSxS\`), despues en PATH y por ultimo en la clave App Paths del registro (HKCU y HKLM), que localiza programas instalados fuera de PATH como `chrome.exe`. Si no hay ejecutable, se acepta una URL valida o un paquete verificado.
  6. El destino es valido (`validate_launch_destination`): `.exe`, `.lnk` o URI admitida (`ms-settings`, `microsoft-edge`, `ms-store`, `ms-windows-store`, `mailto`, `http`, `https`).
  7. El manifiesto del ejecutable no pide elevacion ni `uiAccess` (lee el `.manifest` o el recurso interno con `pefile`; sin manifiesto se permite con confianza media).
- **Plataforma:** los pasos 5 a 7 son los de Windows. En macOS el destino es un `.app` y lo revisa `inspect_bundle_for_preflight` (`launch_macos.py`).

#### `platform_launch.py`, `launch_windows.py` y `launch_macos.py` - flujo unico de apertura

`ApplicationLaunchService.open(nombre)` resuelve (catalogo global o, si no esta, resolucion local del adaptador del SO), pasa el preflight, lanza y verifica proceso y ventana. Lo usan `open_application` y `UICalibrationPipeline`. El adaptador de cada sistema (`get_launch_adapter`) resuelve y lanza: `WindowsLaunchAdapter` (menu Inicio, AUMID, App Paths, PATH) y `MacOSLaunchAdapter` (bundles por LaunchServices, `mdfind` y las carpetas de aplicaciones; rechaza los que siguen en cuarentena sin aprobar). Un nombre que parece una ruta se rechaza.

- **Catalogo con comando sin ruta** (por ejemplo `executable: "chrome"`): si el comando no esta en PATH pero el preflight resolvio y valido una ruta (`executable_path`), se lanza esa ruta como `.exe`.
- **Catalogo sin destino verificable en este equipo:** si el preflight no resuelve el ejecutable y la entrada del catalogo no tiene ejecutable ni URL, o solo un comando sin ruta (`notepad.exe`, `calc.exe`), se resuelve el nombre pedido en el equipo (`_resolve_locally`: PATH, menu Inicio/AUMID, App Paths) y se pasa el preflight del destino encontrado. Si tampoco se encuentra en el equipo, el error no es "no encontrada" (la aplicacion esta en el catalogo): con un comando configurado se devuelve el rechazo del preflight (`no paso el preflight ... executable_not_resolved`), y sin ejecutable ni URL, "no tiene ejecutable ni URL configurados y no se localizo un destino en este equipo". Un fallo interno de la resolucion se devuelve tal cual.
- **Varios destinos locales (`WindowsLaunchAdapter._from_resolution`):** por defecto es ambiguo y se pregunta. `preferir_destino_de_la_misma_aplicacion` solo elige cuando todos son la misma aplicacion del propio Windows: un unico paquete (AUMID) y el resto `.exe` de `%SystemRoot%` o de `WindowsApps` (se usa el AUMID; `System32\calc.exe` es un stub de la Calculadora empaquetada), o, sin paquetes, un unico `.exe` fuera de `WindowsApps` y el resto copias en `WindowsApps` con el mismo nombre de fichero (se usa el de fuera). La confianza del descubrimiento no rompe ambiguedades.
- **Paquetes del menu Inicio:** el `app_id` (AUMID `Familia!App`) de Get-StartApps se conserva en la clasificacion y el candidato descubierto; un candidato sin ruta pero con AUMID se trata como paquete lanzable y lo valida el preflight del destino (`check_launch_target`, shell:AppsFolder).
- **Reutilizacion:** solo se reutiliza una instancia con ventana visible. Si hay procesos con el nombre esperado pero ninguno tiene ventana (navegador residente en segundo plano), se lanza para obtener una ventana nueva.
- **Verificacion** (`ApplicationLaunchAdapter.verify`, espera acotada sin sleep fijo): ventana visible del PID lanzado o de procesos nuevos con el nombre esperado; para aplicaciones de instancia unica, una ventana NUEVA (no presente en la instantanea previa al lanzamiento) de un proceso que ya existia con ese nombre; para AUMID/URI sin nombre de proceso, una ventana nueva cuyo proceso tiene ese AUMID (`WindowsLaunchAdapter`: `GetApplicationUserModelId` sobre el proceso de la ventana y, en las apps alojadas en ApplicationFrameHost, sobre los procesos de sus ventanas hijas) y, si no se puede leer, una ventana nueva cuyo titulo contiene el nombre visible.
- **Procesos propios:** un proceso que ya existia antes de lanzar nunca se registra como abierto por JARVIS. La apertura recordada (idempotencia) deja de valer cuando su proceso termina o su ventana ya no existe o esta escondida (una aplicacion de la Store cerrada). `quit_own(nombre)` sale en macOS del programa que abrio JARVIS cuando ya no le quedan ventanas (`NSRunningApplication.terminate`: lo pide, no lo fuerza); lo usa la calibracion para no dejar el Dock lleno.
- **Accesos directos que arrancan otro programa:** los de Discord, Slack y otras llevan a `Update.exe`, que abre `<Nombre>.exe`: ese es el proceso que se espera. Los de paginas instaladas como aplicacion llevan a `chrome_proxy.exe` y no tienen proceso propio. Cualquier acceso directo vale tambien por la ventana nueva que abre.
- **Version:** `version_of(resultado)` da la version de lo que se ha abierto: la de su destino o, para las aplicaciones del catalogo en Windows, la del ejecutable en marcha. Va en el mapa navegable.
- **Login:** abrir una aplicacion del catalogo no exige tener la sesion iniciada (la aplicacion muestra su pantalla de acceso). El requisito `login_required` queda en la evidencia del resultado y sigue bloqueando el calibrado (`ApplicationPreflight.check`), porque nadie observa el estado de sesion.
- **Cancelacion:** `open(nombre, cancel_event=evento)`. Con el evento puesto antes de lanzar no se lanza ni se consulta nada; puesto mientras se abria, se cierran las ventanas que JARVIS acaba de abrir y verificar (nunca las que ya existian). En los dos casos el resultado es un fallo `cancelled`. Hoy nadie pasa ese evento: el bucle de `main.py` no tiene forma de cancelar una accion en curso.

### 7.3 Descubrimiento (`apps/`) e inventario (`inventory/`)

#### `application_discovery.py` - encontrar aplicaciones instaladas

Busca aplicaciones en fuentes del sistema, las clasifica y las valida sin lanzarlas. Lo usan `launch_windows.py` (resolucion local de `WindowsLaunchAdapter`) y `platform_launch.py`; `main.py` no lo llama directamente.

- `ApplicationDiscovery(...)`: `descubrir_todos()`, `buscar_por_nombre(nombre)`, `buscar_por_nombre_con_desambiguacion(nombre)`, `resolver_aplicacion_por_nombre(nombre)`, `auto_registrar_descubiertos()`, `registrar_candidatos(...)`, `verificar_aislamiento_inventario()`.
- **Fuentes, por orden de prioridad:** aplicacion ya abierta, catalogo conocido, menu Inicio, AppX, desinstaladores del registro, PATH (solo el primer nivel de cada carpeta), App Paths del registro y, por ultimo, el inventario SQLite. Si una fuente falla, las demas siguen.
- **Busqueda por nombre:** cada fuente se filtra por el nombre ANTES de aplicar su limite de resultados (`_fuentes_primarias(limite, nombre_filtro)`), y el inventario se consulta con el filtro en SQL (`search(name_contains=...)`), de modo que la aplicacion no depende de estar entre las primeras entradas. En PATH un ejecutable solo cuenta en la primera carpeta que lo contiene, como al ejecutarlo por nombre. Las rutas del almacen de componentes (`\Windows\WinSxS\`) no se proponen como candidatos.
- **Aplicaciones de Windows en cualquier idioma** (`aplicaciones_integradas_windows.py`): el menu Inicio, los titulos y los recursos de version estan traducidos. Para las aplicaciones que trae Windows (Bloc de notas, Calculadora, Paint, Explorador de archivos, Configuracion, Fotos, Camara, Reloj, Recortes, Grabadora, Microsoft Store, Terminal, Notas rapidas, Reproductor multimedia, Peliculas y TV, El Tiempo, Mapas, Panel de control, Mapa de caracteres, WordPad, Reproductor de Windows Media, Edge) la tabla da sus nombres en espanol e ingles y sus identificadores fijos (familia de paquete del AUMID, AUMID completo o `.exe`). Si el nombre pedido coincide exactamente (sin tildes ni mayusculas) con uno de ellos, la busqueda acepta tambien la entrada del menu Inicio con esa familia de paquete o con el nombre en el otro idioma, y el `.exe` en PATH/App Paths: "calculadora" encuentra "Calculator" en un Windows en ingles. Sin coincidencias parciales ("explorer" no trae "Internet Explorer"). No incluye herramientas que `CalibrationManager` trata como riesgo (Administrador de tareas, Lupa, Escritorio remoto). Las aplicaciones de terceros se llaman igual en todos los idiomas y no necesitan entrada.
- **Ambiguedad:** si hay varios candidatos y no exactamente una fuente de autoridad (abierta o catalogo), el resultado se marca como ambiguo y requiere preguntar al usuario.
- **Identidad estable** (nunca la ruta ni el idioma): `paquete:<AUMID>` (evidencia `paquete_id:` o `app_id` de Get-StartApps), `fabexe:<fabricante>:<ejecutable.exe>`, `fabprod:<fabricante>:<producto>` (solo sin `.exe` conocido), `nombre:<nombre>` o `candidato:<id>`. El producto no identifica: lo comparten aplicaciones distintas (todos los `.exe` de Windows, Word y Excel) y en Windows esta traducido. El clasificador nombra los `.exe` de `%SystemRoot%` por su `FileDescription` ("Bloc de notas" / "Notepad") y no por el producto comun. El auto-registro hace upsert en `data/memory/entities.json` sin inventar capacidades y sin la ruta ni la carpeta del usuario: ese catalogo viaja por git, y la ruta de cada equipo esta en su SQLite.
- **Limitaciones:** la confianza se guarda como texto en una columna numerica; cada candidato lanza un PowerShell (lento).

#### `application_launch_classifier.py` - tipo de lanzamiento

`LaunchClassifier.classify_candidate(candidato)` -> `LaunchClassification`:

- **Tipo de lanzamiento** (`LaunchType`): `ejecutable`, `acceso_directo`, `uri_aplicacion`, `paquete`, `bundle` (`.app` de macOS), `lanzador` (Steam, Epic...).
- **Subtipo** (`LaunchSubtype`): `gui_aplicacion`, `herramienta_cli`, `servicio`, `controlador`, `biblioteca`, `instalador`, `actualizador`, `desinstalador`, `componente_auxiliar`, `desconocido`. Se decide por extension, palabras en el nombre o la ruta y el subsistema del ejecutable.
- **Lanzable y confianza:** segun el tipo y la evidencia (version del fichero, ubicacion de instalacion, cabecera PE).
- `leer_version_archivo_windows` y `resolver_target_acceso_directo` solo funcionan en Windows.

#### `system_inventory.py` - contrato y escaneo del inventario

- `generate_machine_id()`: identificador de este equipo, guardado en `data/machine_id` la primera vez (no viaja por git). Asi no cambia al cambiar el nombre del equipo ni coincide con el de otro que se llame igual.
- `InventoryEntry`, `InventoryContract` (alcance, exclusiones, privacidad: nunca lee contenido de ficheros), exclusiones tecnicas (`$Recycle.Bin`, `pagefile.sys`, `/proc`, `/private/var/folders`...).
- Enumeracion de volumenes para Windows, Linux y macOS.
- `RecorridoVolumen`: recorrido iterativo con pausa, cancelacion y limites de CPU, memoria y disco. En Windows las junctions y enlaces simbolicos se reconocen por su reparse point (`tipo_enlace_entrada_windows`: etiqueta `MOUNT_POINT`/`SYMLINK` o bit "name surrogate") y se registran como `junction`/`symlink` sin recorrerse; los reparse points sin redireccion (carpetas de OneDrive, AppExecLink) se tratan como directorios o ficheros normales. Un directorio real se identifica por su propia ruta normalizada (sin `realpath`), asi que una junction hermana (`Documents and Settings`, `Archivos de programa`) no oculta `C:\Users` ni `C:\Program Files`. `conservar_entradas=False` evita guardar en memoria las entradas ya emitidas.
- `EscanerRutaVolumen` / `escanear_volumen` / `escanear_ruta`: escaneo con `scan_run` en SQLite e insercion por lotes sin retener entradas en memoria. Si la clave unica rechaza una ruta repetida dentro del mismo escaneo, el lote se reinserta entrada a entrada y la repetida cuenta como error `entrada_duplicada`. Ante una excepcion o una interrupcion manual, guarda el ultimo lote, cierra el `scan_run` como `error` o `interrumpido` (liberando el bloqueo) y propaga la excepcion.
- `es_ruta_almacen_componentes(ruta)`: True para rutas dentro de `\Windows\WinSxS\`.
- `GestorPrimerInventario`: `main.py` lo usa al arrancar. Si este equipo no tiene ningun escaneo correcto, lanza en segundo plano un **inventario completo de los discos locales** (ni unidades de red ni extraibles). Se omite con `python main.py --sin-inventario`.
- Politicas de refresco, caducidad y retencion; validacion de rutas para lanzar.

#### `system_inventory_storage.py` - base de datos del inventario

`SystemInventoryStorage(db_path="data/system_inventory.sqlite3")`: esquema, migraciones y proteccion descritos en `docs/readme/README_DATA.md`. Metodos principales: `initialize`, `verificar_identidad_equipo`, `begin_scan_run`/`end_scan_run`, `insert_file_entries`, `insert_application_candidates`, `search` (filtros por nombre exacto, subcadena del nombre `name_contains` con comodines LIKE escapados, extension, tipo, volumen, solo volumenes montados; con filtro por nombre fija el indice anteponiendo `+` a los demas terminos y al ORDER BY: nombre exacto por `idx_file_entries_name`, subcadena con extension por `idx_file_entries_extension`, porque sin `ANALYZE` SQLite recorria toda la tabla por el indice de rutas; `search_by_name` y `count` aplican lo mismo), `buscar_candidatos_para_orden`, `revalidar_destino_aplicacion`, refrescos, deteccion de cambios, copias de seguridad, `write_manifest`.

La ruta por defecto es relativa al directorio de trabajo; `main.py` pasa siempre la absoluta del proyecto. Cada hilo usa su propia conexion.

#### `filesystem_observer.py` y `process_tree.py`

- `FileSystemObserver(callback)`: avisa de cambios en el disco con `watchdog`. Opcional y sin uso fuera de los tests.
- `process_tree.py`: utilidades de tests para Windows (`obtener_pids_por_nombre`, `esperar_pid_nuevo`, `cerrar_procesos_nuevos`) que cierran solo los procesos nuevos, nunca los del usuario.

### 7.4 Calibracion (`src/hands/calibration/`)

**Que significa calibrar en JARVIS hoy:** abrir o reutilizar la ventana de una aplicacion, leer su arbol de accesibilidad (y, si no basta, la imagen con Qwen3-VL, OmniParser y PaddleOCR), quedarse con los controles que pasan la puerta de calidad y guardarlos en un perfil de la base SQLite local, ligado a este equipo, a la ventana y a la configuracion de pantallas. `CalibrationManager.calibrate_application(app, monitor)` resuelve el nombre y delega en el pipeline unico de abajo.

El fichero heredado `data/macros_coords.json` (coordenadas absolutas por monitor, sin equipo ni ventana) solo se lee: sus puntos siguen disponibles como recursos de `CoordinateManager`, pero no cuentan para decidir si una aplicacion esta calibrada. Su formato esta en `README_DATA.md`.

#### `calibration_pipeline.py` - pipeline unico de calibracion

`UICalibrationPipeline(...).calibrate(app, monitor_reference=None, policy="product"|"test", depth="surface"|"deep"|"branch", reuse_window=True)` -> `CalibrationReport`. Lo usan la prueba real de calibracion y `delegate_legacy_calibration`. Etapas en orden (la primera que falla queda en `stage_failed`):

```
preflight (politica de calibracion) -> capabilities -> launch (ApplicationLaunchService.open)
  -> monitor (politica o referencia del usuario) -> window (mover, maximizar, primer plano)
  -> stability (capturas o arbol estables) -> environment -> accessibility (arbol UIA/AX)
  -> capture (mss del area visible de la ventana) -> detection (UIA + Qwen3-VL + OmniParser/PaddleOCR si estan)
  -> fusion -> quality_gate -> pointer_verification (mueve el puntero, nunca hace clic) -> persistence (SQLite)
  -> limpieza: borra temporales, devuelve el puntero, cierra lo que abrio o restaura la ventana del usuario
     y devuelve el primer plano a la ventana que el usuario tenia delante antes de abrir
```

- **Cancelar:** `UICalibrationPipeline.cancel()` (o `CalibrationManager.cancel_calibration()`): la etapa en marcha termina, la siguiente no empieza (`stage_failed` con "calibracion cancelada"), la exploracion en profundidad se detiene en su siguiente paso y se hace la limpieza de siempre. Si aun no se habia guardado, no queda perfil; la calibracion siguiente empieza limpia. Hoy nadie la llama desde el bucle de voz (FASE 15).
- **Primer plano:** si la ventana que estaba delante ya no existe o no se deja activar, queda un aviso en `warnings` y el resultado no cambia. Una ventana del usuario que estaba minimizada queda restaurada (el contrato de escritorio no tiene minimizar).

- **Qwen3-VL:** se envia una copia de la captura con el lado mayor <= `vision_max_side` (1600 px), se piden `vision_max_elements` (40) elementos con `num_predict = 60 x elementos + 400`, y la llamada tiene un presupuesto total de `vision_timeout` (300 s) con respuesta parcial (ver `vision.py`). Las cajas vuelven normalizadas 0..1000 y se convierten con el tamano de la captura original. Una respuesta cortada conserva los elementos completos (`UniversalVisualCalibrator._parse_response`, aviso y `metrics["qwen3vl"]["truncated"]`). Si Ollama no responde, la calibracion sigue con la accesibilidad.
- **Apps empaquetadas (ApplicationFrameHost):** su ventana muestra primero una pantalla de carga estable. Tras la estabilidad, si la ventana es de `applicationframehost.exe`, se sondea el arbol de accesibilidad hasta que tenga `min_accessible_controls` (5) controles accionables o pasen `hosted_content_timeout` (20 s), y despues se espera otra vez a que la imagen no cambie. Queda en `metrics["hosted_content"]` (segundos esperados, controles accionables, `ready`); si no aparece contenido se anota un aviso y la calibracion sigue.
- **Identificadores de control:** `id:<identificador de accesibilidad>` o `<tipo>:<nombre>`, con `@<rol nativo>` si lo hay. Si dos controles dan el mismo id (textos de OCR repetidos, controles sin nombre), se anade `#1`, `#2`... en orden de lectura (arriba-abajo, izquierda-derecha): el perfil exige ids unicos.
- **Foco antes del puntero:** si la ventana de prueba no esta en primer plano se reactiva una vez, se anota en `warnings` y `metrics["focus_restored"]` que aplicacion y PID tenian el foco, y `verify_before_action` comprueba despues foco, geometria, monitor e identidad.
- **Metricas** (`report.metrics`): `timings` por etapa, `total_seconds`, `candidates_by_source`, `qwen3vl` (tamano enviado, segundos, elementos), puerta de calidad, `pointer_checks`/`pointer_verified`.
- **Diagnostico previo en Windows:** `python scripts/diagnostico_calibracion_windows.py` (no abre aplicaciones; como el lanzador de produccion, registra en `data/memory/entities.json` las aplicaciones que resuelve): Python/SQLite, capacidades y monitores, Ollama y una llamada corta a Qwen3-VL con su latencia, verificacion del inventario al abrir, tiempo de `shell:AppsFolder` y resolucion de "calculadora"/"calculator"/"notepad".
- **Deteccion visual solo si hace falta:** con `visual_detectors="auto"` (por defecto) Qwen3-VL, OmniParser y PaddleOCR solo se usan si no hay arbol de accesibilidad o da menos de `min_accessible_controls` (5) controles accionables (`metrics["visual_detection"]` dice si se usaron y por que); `"always"`/`"never"` lo fuerzan. El manifiesto de detectores y los adaptadores se crean una vez por proceso (`detector_manifest.obtener_manifiesto`, `obtener_adaptador_omniparser`, `obtener_adaptador_paddleocr`): antes cada calibracion cargaba los modelos dos veces.
- **Profundidad (`depth="deep"`):** exploracion con `DeepUIExplorer` en modo clic (pestanas, menus y, con `explore_navigation=True`, elementos de navegacion dentro de `navigation_containers`, por defecto el panel NavigationView de WinUI); si la app la abrio JARVIS, las transiciones sin vuelta se resuelven reiniciandola (si al reabrirla sale una ventana del usuario, la exploracion se para y no la toca). En un navegador del usuario se usa una pestana temporal, las suyas no se recorren y solo se cierra una pestana si delante hay una en blanco. El mapa se guarda en `data/ui_maps/<machine_id>/<app>.json` (no se sube: `.gitignore`) y se reproduce cada camino con las coordenadas guardadas, 180 s como mucho (`report.exploration["path_verification"]`: `ok`, `failed`, `pending`; `ui_map_path`). Una exploracion detenida (error o `cancel()`) o de una sola rama no sustituye a un mapa mas completo de la misma version: le anade las pantallas nuevas que haya visto (`merge_navigation_map`). La que agota su tiempo si lo sustituye.
- **Procesos auxiliares sin consola:** las llamadas a `powershell`, `tasklist` y `taskkill` usan `CREATE_NO_WINDOW`, para que una consola nueva no quite el primer plano a la ventana calibrada cuando JARVIS no tiene consola propia.

#### `ui_exploration.py` y `ui_navigation_map.py` - mapa navegable y verificado

`DeepUIExplorer(adapter, policy, budget, interaction="accessibility"|"click", reset_root=None)` recorre la aplicacion en anchura desde el estado raiz: reproduce el camino de cada estado desde la raiz, ejecuta una accion segura, observa el resultado y vuelve comprobando que la interfaz es la de antes.

- **Acciones:** expandir, pestana, abrir menu (un `MenuItem`/`MenuBarItem` que expone expandir se abre como menu: en modo clic se pulsa con el raton y se vuelve con Escape), abrir dialogo (opcional) y `navigate` (seleccionar `ListItem`/`TreeItem` de una lista de navegacion; `ExplorationSafetyPolicy(allow_navigation=True, navigation_containers=...)`). Nunca: escribir, alternar, invocar hojas, opciones de desplegables (antepasado `ComboBox`), nada de la barra de titulo (tampoco su menu Sistema) ni elementos fuera de los contenedores de navegacion indicados. Las etiquetas prohibidas (guardar, borrar, enviar...) en espanol e ingles se saltan y se informan, en cualquier forma en que se de la orden ("elimina", "envialo", "suscribete"); "Inicio", "Guardados" o "Borradores" son sitios y si se visitan.
- **Identidad de un elemento:** identificador, nombre, rol y padre. El identificador solo no basta: en Qt lo comparten los elementos de una lista. Solo se cierran ventanas que aparecen justo tras una accion de la exploracion: varias aplicaciones de la Store viven en el mismo proceso.
- **Modo clic:** pestanas, menus y navegacion se pulsan con el raton en el centro de la caja del elemento; antes del clic `PointerVerifier` comprueba primer plano, posicion real del puntero y que el elemento bajo el puntero coincide con la caja. Si no, no hay clic.
- **Evidencia por transicion** (`UITransition.evidence`): metodo, punto, comprobacion del puntero y del elemento, estado antes y despues, `changed`, `element_key`. Una accion sin cambio queda como bucle con `changed=False` y en `no_effect`.
- **Vuelta:** colapsar, Escape, seleccionar el hermano previo (pestanas y navegacion), cerrar la ventana abierta o, si nada funciona y hay `reset_root` (solo apps abiertas por JARVIS), reiniciar la app y repetir la ruta. La comparacion de estados no depende de los ids de ventana (cambian al reiniciar).
- **Capa fisica** (`ExplorationResult.physical_states`): por estado, elementos interactivos visibles con `bbox` (escritorio) y `box_client_norm` (0..1 del area cliente de la ventana principal) y etiquetas `identificador|nombre` de lo visible.

`ui_navigation_map.py`:

- `build_navigation_map(resultado, app_key, machine_id, window, display)` -> JSON: `states` (profundidad, `path_from_root`, `labels`, `elements` con coordenadas), `transitions` con evidencia, `exploration` (acciones, segundos, reinicios, prohibidos, sin efecto, errores) y `path_verification`. `save_navigation_map` (escritura atomica en `data/ui_maps/<machine_id>/<app>.json`), `load_navigation_map`, `find_elements(mapa, "manolito")`.
- `UINavigator(explorer, mapa, window_id, pid, coordinates="live"|"stored")`: `go_to(estado)` reinicia a la raiz y sigue el camino paso a paso. Antes de cada clic localiza el elemento en el arbol de accesibilidad actual por su referencia logica (identificador o nombre, rol, padre, profundidad). Con `"live"` (por defecto) pulsa en su caja ACTUAL, de modo que un contenido desplazado (un contacto nuevo arriba) no lleva a otro elemento; si hay varios iguales usa la caja GUARDADA (normalizada al area cliente y recalculada sobre la ventana actual), y solo si en ese punto esta uno de ellos; si no hay ninguno, no pulsa. Con `"stored"` usa siempre la guardada y, si el elemento esta en el arbol y el punto no cae en su caja actual, no pulsa. Despues `PointerVerifier` comprueba posicion real, ventana y elemento bajo el puntero, y tras el clic se verifica el estado: huella exacta o presencia de las etiquetas que distinguen el estado esperado del anterior ("Chat con Manolito" no pasa por "Chat con Lucia"). Cada paso (`StepEvidence`) anota `coordinate_source`, `identity_ok` y `stored_offset_px`. `click_stored`, `type_into(..., allow_text=True)` (solo apps propias de prueba). `verify_all_paths` reproduce todos los caminos siempre con coordenadas guardadas (prueba de que el mapa sirve) y anota el resultado en el mapa; con `keep_going` se puede cortar y los que faltan quedan como `pending`.
- `find_elements` compara sin mayusculas, acentos ni puntuacion.

#### Niveles de exploracion, resolvedor, exploracion visual, vigencia y uso del mapa

Escrito en el Mac sin ejecutar (pendiente de las pruebas de Windows):

- **Niveles** (`ExplorationSafetyPolicy.for_level`): `segura` (menus y pestanas, por defecto), `navegacion` (ademas listas de navegacion) y `amplia` (ademas `activate`: botones, enlaces y controles con Invoke que no sean de valor, ni de la barra de titulo, ni esten fuera de la ventana, ni lleven un termino prohibido). "Calibra X a fondo en modo amplio" llega como `level` a `calibrar_aplicacion_profunda`. La vuelta admite ademas el boton atras de la propia aplicacion.
- **`ui_element_resolver.py`** - `LiveElementResolver(navigator).resolve(texto, choice=None)` -> `ElementResolution` (`found`, `ambiguous`, `not_found`): busca sin tildes ni mayusculas (y por equivalentes es/en como ajustes/settings) en el arbol actual; si no esta, va a los estados del mapa donde aparece ese elemento o una lista y vuelve a mirar; el buscador de la aplicacion solo se usa con `allow_search_text=True`. Con varios candidatos devuelve la pregunta y no elige.
- **`visual_exploration.py`** - `VisualTreeAdapter(adapter, detect)`: para aplicaciones sin arbol de accesibilidad util. Construye el arbol con los controles vistos en la captura (Qwen3-VL, OmniParser, OCR), reconoce los estados por imagen y solo deja pulsar boton, enlace o menu. El pipeline la usa en el nivel `amplia` cuando la accesibilidad da menos de 5 controles (los botones del marco de la ventana no cuentan) y le da hasta 600 s. En los otros niveles, si la aplicacion tiene algun control accesible explora por accesibilidad y, si no tiene ninguno, dice que hay que pedir el modo amplio. Su mapa lleva `visual: true`: sirve para saber que hay, no para pulsar por el nombre.
- **`ui_map_validity.py`** - el mapa guarda version de la aplicacion, monitor, escala, DPI y tamano del area cliente. `assess_map_validity` -> `MapValidity`: cambiar escala, DPI o tamano caduca solo las coordenadas (el navegador localiza en vivo y `refresh_coordinates`/`refresh_map` las vuelven a tomar); cambiar la version mayor (de la 143 a la 144) o el estado raiz caduca la estructura y hay que explorar de nuevo; una actualizacion menor o cambiar solo de monitor se anota y no caduca nada. Un camino que deja de reproducirse queda en `invalid_edges`; el resolvedor lo vuelve a probar cuando le hace falta y, si llega, deja de estarlo.
- **`ui_map_actions.py`** - `MapInteraction.activate(app, elemento, choice=None, allow_text=False)` -> `MapActionResult`: abre o reutiliza la aplicacion con el lanzador de produccion, la trae al frente, exige un mapa vigente, localiza el elemento con el resolvedor y lo pulsa con clic verificado bajo la politica del nivel amplio. Estados: `activated`, `no_change` (se pulso y nada cambio: no se da por hecho), `ambiguous`, `not_found`, `forbidden`, `not_verified`, `app_unavailable`, `map_missing`, `map_obsolete`, `map_visual` (el mapa se hizo mirando la pantalla). Se puede pulsar un elemento de cualquier lista: lo pide el usuario. La barra de menus de macOS (Archivo, Edicion...) no es de la ventana y no entra en el mapa. Entrada unica: `CalibrationManager.activate_application_element` y la accion registrada `activar_elemento_aplicacion(app_name, element, choice, allow_text)`.

#### `calibration_manager.py`

`get_calibration_manager()` -> `CalibrationManager`:

- `calibrate_application(app, screen_number=None)` -> `CalibrationResult`: sin monitor, calibra el monitor donde esta la ventana; con monitor, mueve antes la ventana alli.
- `is_application_calibrated(app)`: verdadero solo con un perfil validado de este equipo (las coordenadas heredadas de `macros_coords.json` no cuentan).
- **Clave de cada aplicacion** (`_get_storage_application_key` sobre su nombre en el catalogo): el nombre entero, sin articulo y con sus alias conocidos ("Bloc de notas" y Notepad son la misma). "Notepad++" o "Paint.NET" no comparten la de otra por parecerse. Una pagina web del catalogo (YouTube) no se calibra: se dice sin abrirla.
- `calibrate_all_applications(applications=None, force=False)`: varias aplicaciones (maximo `calibration.max_applications`, por defecto 3), saltando las ya calibradas.
- `discover_applications()`: en Windows, menu Inicio, accesos directos, AppX y desinstaladores via PowerShell (sin busqueda recursiva de disco); en macOS, los bundles `.app` del primer nivel de `/Applications`, `~/Applications` y `/System/Applications`, con el nombre y el identificador de su `Info.plist` (`source: "bundle"`). Las dos pasan el mismo filtro de nombres.
- `cancel_calibration()`: pide detener la calibracion en curso (ver el pipeline).
- `launch_application(app)`, `move_window_to_monitor(...)`, `verify_visible_window_for_application(...)`, `wait_for_application_window(...)`.
- **Reutilizar ventana:** puntua las ventanas abiertas (proceso esperado, titulo, tamano, foco) y reutiliza la mejor si supera el umbral; si no, lanza la aplicacion y espera una ventana nueva (10 s por defecto).
- **Seguridad:**
  - `calibration.enabled = false` en `config.json` impide calibrar: falla en `preflight` sin abrir, capturar ni guardar nada.
  - Las consolas (cmd, Simbolo del sistema, PowerShell, Windows Terminal, Terminal, iTerm) se descubren y se pueden abrir, pero no se calibran.
  - En macOS tampoco se descubren ni se calibran Acceso a Llaveros, Contrasenas, Monitor de Actividad, Utilidad de Discos, Asistente de Migracion, Asistente Boot Camp, Utilidad de Directorios, Compartir Pantalla, Editor de Scripts y Automator (por su nombre en espanol o en ingles).
  - VS Code, juegos y herramientas administrativas se ignoran siempre. Las herramientas administrativas y de accesibilidad se reconocen por su nombre en espanol y en ingles (Administrador de tareas / Task Manager, Narrador / Narrator, Teclado en pantalla / On-Screen Keyboard, Editor del Registro / Registry Editor, Servicios / Services, etc.), porque el menu Inicio esta traducido.
  - Las ventanas creadas por JARVIS se cierran al terminar (y en macOS sale del programa si no le quedan mas); las del usuario se restauran a su estado original.
  - En navegadores ya abiertos por el usuario se abre una pestana temporal con Ctrl+T y se cierra con Ctrl+W. Si el foco falla, esas teclas podrian ir a otra ventana.
- **Persistencia:** la calibracion se guarda en SQLite por equipo (`CalibrationProfileStore`); `data/macros_coords.json` solo se lee como dato heredado. El lanzamiento propio del gestor deja `data/launch_evidence.json`.
- **Windows y macOS:** calibrar (`calibrate_application`, por el pipeline y el contrato de escritorio) y descubrir funcionan en los dos. El lanzamiento propio del gestor (`launch_application`, `move_window_to_monitor`, `verify_visible_window_for_application`, `wait_for_application_window`) es solo de Windows (Win32, `pygetwindow`). `calibrate_all_applications()` sin aplicaciones que calibrar devuelve `success False` con `error`.

#### `universal_visual_calibrator.py`

`UniversalVisualCalibrator.calibrate(app, monitor, ruta_captura)`:

- Pide a `qwen3-vl:8b-instruct` (via `src/eyes/vision/vision.py`) un JSON con hasta 80 elementos y su caja normalizada 0..1000.
- Descarta lo no interactivo, los tipos bloqueados (fondo, barra de tareas...), la confianza inferior a 0.30 y las cajas fuera del monitor.
- Convierte caja -> pixeles de la imagen -> pixeles del monitor -> coordenadas absolutas del escritorio virtual.
- No guarda nada. `CalibrationPolicy` bloquea IDE, consolas, juegos y herramientas de sistema.

#### `calibrator.py`

`get_enhanced_calibrator()` -> `EnhancedCalibrator`: capa para el planificador sobre `CalibrationManager`.

- `calibrate_applications(app=None, force=False)` calibra en todos los monitores.
- `check_element_calibration`, `calibrate_element_if_needed`, `get_element_coordinates`, `get_calibration_requirements_for_goal`.
- Estrategias: calibracion visual y atajo de teclado.
- Solo calibra si hay adaptador de escritorio para el sistema (Windows o macOS) y este enumera al menos un monitor (`_verify_system`).
- `can_use_element(id, estado)`, `calibrate_element_if_needed(id, estado)` y la busqueda de otra estrategia cuando la primera falla respetan la politica del elemento (`NEVER` no calibra; `ASK` solo con `allow_auto_calibration`).

#### `coordinate_manager.py`

`get_coordinate_manager()` -> `CoordinateManager`: lee `data/macros_coords.json` y expone recursos de interfaz (`UIResource`) con sus coordenadas por monitor.

- `validate_macros_coords(datos)` -> lista de problemas del fichero (vacia si cumple el formato). Al cargar se avisa de cada uno y se carga solo lo valido; el fichero nunca se reescribe.
- **Claves:** un recurso es `<aplicacion>.<elemento>`. `get_ui_resource` busca la clave exacta y, si no esta, con la aplicacion normalizada como la guarda la calibracion: "Chrome.address_bar", "Google Chrome.address_bar" y "app_chrome.address_bar" son "chrome.address_bar".
- `element_status(aplicacion, elemento)` -> `calibrated` (tiene coordenadas), `known` (se conoce y falta calibrarlo) o `unknown` (no consta).
- `audit_legacy_calibrations()` -> lo heredado que no encaja con este equipo (`monitor_missing`, `point_outside_monitor`, `uncalibrated`, `unknown_element`), sin borrar ni corregir nada.

- `get_ui_resource("app.elemento")`, `get_resource_coordinates`, `get_calibrated_coordinate`, `validate_resource_for_action`, `get_calibration_strategy`, `screen_number_from_key("s2") -> 2`.
- `get_resource_coordinates(recurso, pantalla)`: con una pantalla pedida devuelve solo el punto calibrado en esa pantalla (`None` si no lo hay; antes caia al de otro monitor). Sin pantalla usa el monitor activo.
- `save_calibration(recurso, datos)` solo guarda en memoria y en el monitor 1; sin `x` e `y` devuelve `False` y no registra nada.
- Hoy ningun codigo de `src/` usa estas coordenadas para hacer clic.

#### `get_coords.py` - calibrador manual de la macro de Riot

`calibrar_api_key_riot_macro(screen_number=None)`: el usuario coloca el raton en 8 puntos y lo deja quieto 2 segundos en cada uno. Se guardan coordenadas absolutas por monitor en `data/macros_coords.json` (clave `macros.riot_api`), con escritura atomica y copia `.bak`. Script manual: no lo llama ningun modulo. La clave `macros` no coincide con la estructura actual del fichero (`calibraciones`/`legacy_data`).

#### Deteccion multi-fuente (`src/hands/detection/`)

Piezas con las que el pipeline de calibracion detecta controles combinando accesibilidad, vision y OCR.

| Fichero | Que hace |
|---|---|
| `ui_automation_adapter.py` | `UIAutomationAdapter.enumerate_window(hwnd, pid)` lee el arbol de controles de una ventana con UI Automation (`pywinauto`, y COM como respaldo). Solo lectura. `get_actionable_elements` filtra los que tienen patrones de accion (Invoke, Value, Toggle...). `classify_framework` identifica Win32, WinForms, WPF, UWP, Qt, Chromium/Electron, etc. Solo Windows. |
| `omniparser_adapter.py` | `OmniParserAdapter(model_path).detect(imagen)` detecta regiones que parecen interactivas con OmniParser V2 `icon_detect_v3` (torch, CUDA si hay). Nunca descarga el modelo por su cuenta. |
| `paddleocr_adapter.py` | `PaddleOCRAdapter(model_dir).detect(imagen)` lee texto con PaddleOCR (motor onnxruntime, PP-OCRv5). `associate_with_candidates` asocia etiquetas a controles cercanos sin convertir un texto en boton. |
| `detector_manifest.py` | `build_detector_manifest()` informa de que detectores estan realmente disponibles (UIA, OmniParser, PaddleOCR, Qwen3-VL, OpenCV), con version, pesos, dispositivo y licencia. Para Qwen3-VL comprueba en Ollama el mismo modelo que usa `vision.py` (`QWEN3VL_MODEL_DEFECTO` = `qwen3-vl:8b-instruct`). No descarga nada. |
| `window_evidence_validator.py` | `WindowEvidenceValidator(hwnd, pid).validate_all(...)` comprueba que el arbol, la captura y los candidatos pertenecen a la ventana objetivo y rechaza capturas del escritorio entero y cajas invalidas, solapadas o fuera de ventana. Solo Windows. |

La fusion de todas estas fuentes esta en `src/eyes/detection/visual_ui_detector_fusion.py` (seccion 6).

#### Navegadores y aplicaciones heredadas: `browsers/` y `apps/windows/`

Ya no calibran por su cuenta: delegan en `CalibrationManager.calibrate_application`.

- **`chrome/`** (`__init__.py`, `chrome.py`, `chrome_calibrator.py`): el unico en uso. Registra las acciones `abrir_chrome` (delega en `open_application("Chrome")`), `abrir_chrome_pantalla`, `cerrar_chrome` (destructiva), `calibrar_chrome`, `mover_chrome_pantalla` y `maximizar_chrome`, una sola vez (en `chrome.py`). Cuando algo falla lanzan una excepcion; ya no devuelven un texto de error.
- **`tabs.py`**: pestanas de cualquier navegador conocido (Chrome, Edge, Firefox, Brave, Opera, Safari), por atajos del contrato de escritorio: `browser_new_tab(app)`, `browser_close_tab(app)` (solo si JARVIS abrio alguna pestana en esa ventana; cierra la activa) y `browser_switch_tab(app, forward=True)`. Sin decir cual, el navegador que este delante; con varias ventanas del mismo, la que este delante. Antes de teclear identifican la ventana y la traen al frente; si no pueden, fallan sin teclear.
- **`edge/`** (`edge.py`, `calibrator_edge.py`), **`firefox/`** (`firefox.py`, `calibrator_firefox.py`) y **`windows/`** (`windows.py`, `calibrator_windows.py`): codigo heredado que no importa nadie (salvo un test de `windows/`). Sus calibradores siempre informan exito aunque la calibracion falle.

### 7.5 Acciones y ejecucion (`actions/` e `input/`)

#### `action_registry.py` - registro de acciones

Es el contrato entre lo que JARVIS sabe hacer y quien lo pide (el ejecutor heredado o el planificador).

- Decorador `@register_action(name, description, action_type, category, parameters, preconditions, effects, cost, success_checker, ...)`: registra una funcion. Si no se dan parametros, se sacan de su firma.
- `register_module("src.hands.browsers.chrome")`: registra todas las funciones decoradas de un modulo.
- `get_action_registry()` -> `ActionRegistry`: `get_action`, `get_all_actions`, `get_plannable_actions`, `validate_action(nombre, params)`, `can_execute(nombre, params, estado)`, `execute_action(nombre, params)`, `get_action_cost`.
- `ActionType`: `application`, `system`, `navigation`, `interaction`, `calibration`.
- Registrar otra vez el mismo nombre sobrescribe la accion anterior.
- **Puerta de preflight:** `set_preflight_gate(funcion)` fija una comprobacion que `execute_action` consulta antes de llamar a la funcion de la accion. Si devuelve un `OperationError`, la accion no se ejecuta y se lanza `OperationFailed` (con el error en `operation_error`). `main.py` instala `preflight_action` (`action_preflight.py`): las acciones de teclado y raton (`ActionType.INTERACTION`) no se despachan si el sistema no deja controlarlos (`INPUT_CONTROL` en `SIN_PERMISO` o `NO_SOPORTADO`; el mensaje lleva las instrucciones del adaptador, por ejemplo activar Accesibilidad en macOS), y ninguna accion con `app_name` actua sobre una herramienta administrativa. Sin instalar la puerta, el registro despacha como siempre.
- **Observador de resultados:** `set_outcome_observer(funcion)` avisa una vez de cada accion que ha llegado a ejecutarse, con sus parametros, si salio bien y cuanto tardo. Un rechazo previo (accion desconocida, parametros, preflight) no cuenta. `main.py` pone `record_action_outcome` (seccion 5.4); si falla, la accion no se entera.
- `ActionInfo.matches_preconditions(estado)`, `unmet_preconditions(estado)` (cuales faltan y por que) y `apply_effects(estado, resultado)` (todos o ninguno, sobre una copia). Un numero o un objeto cualquiera no vale como precondicion: bloquea la accion.
- **Resultado comun:** `normalize_action_result(resultado)` devuelve `success`, `message`, `error` y `data`. Una accion que falla lanza una excepcion; lo que devuelve sin lanzar es un exito salvo que diga lo contrario: `None`, `False`, un diccionario con `error` o `error_message`, con `success` falso, con un `status` que no es de exito o con `verified` falso, o un objeto con `status`/`success` negativos. La usan el ejecutor de planes, `TaskExecutor` y `UnifiedExecutor`: los tres deciden igual.
- Una precondicion tiene que ser un hecho que alguna accion produce o que el ejecutor deriva del estado de las aplicaciones. Las acciones de teclado no declaran ninguna: las que tenian (campo enfocado, texto seleccionado, teclado disponible) no las producia ni observaba nadie y, con estado, impedian ejecutarlas siempre.

#### `executor.py` - ejecutor de planes

`get_executor()` -> `Executor`: ejecuta acciones sueltas, planes y objetivos.

- `execute_action(nombre, params, state, verify, timeout)`: valida, comprueba precondiciones, ejecuta y verifica el exito. Si vence el timeout, la accion ya iniciada no se cancela.
- Todo se despacha por el registro: un paso cuyo nombre no es una accion registrada falla; ya no se llama a funciones sueltas de un modulo.
- `execute_plan(plan)`: paso a paso. Solo reintenta los pasos que se declaran seguros (`retry_safe`) y, si un paso falla, prueba sus alternativas declaradas. El resultado dice por que fallo (`failure_kind`: `precondition`, `action`, `verification`, `timeout`, `cancelled`, `invalid`), que dio cada paso (`step_results`) y si quedo a medias (`partial_success`).
- Un fallo de verificacion o un tiempo agotado deja el resultado en duda (la accion pudo tener efecto): no se reintenta ni se prueba otra via.
- `execute_plan_with_replan(plan, goal, max_replan_attempts, start_index, plan_id)`: si un paso falla lo sustituye por una alternativa declarada, por otra accion registrada de la misma capacidad o, con un `Goal`, por lo que diga `Planner.replan` (un cambio local o un plan entero desde el estado actual, que deja sin ejecutar los pasos viejos que quedaban). Una accion ya probada en un paso no se vuelve a proponer. Devuelve `stop_reason` (`completed`, `goal_achieved`, `replan_limit`, `no_alternative`, `not_replannable`, `cancelled`) y `alternatives_used`.
- Cada paso confirmado deja sus efectos declarados como hechos del estado y se guarda como ultimo paso correcto (`last_execution` en el estado del mundo, con `plan_id` e indice). `checkpoint_index(plan, plan_id)` da el paso por el que reanudar ese plan; si lo guardado no es de ese plan o el paso ha cambiado, 0.
- `cancel()`: el paso en marcha termina y el siguiente no empieza; el plan siguiente no hereda la cancelacion. `clear_cancellation()` la retira.
- `execute_goal(goal, confirm=None)`: mira en el SO si la aplicacion del objetivo esta abierta (por su proceso; para cerrar y para comprobar el resultado, tambien por sus ventanas identificadas) y si hay navegador (`browser_available`), planifica con `Planner`, ejecuta y vuelve a mirar (`goal_verified`; None en los objetivos de navegar). Si las acciones terminan bien pero el sistema no muestra el objetivo cumplido, devuelve error. `confirm(pasos)` puede devolver una pregunta: entonces no se ejecuta nada y el resultado lleva `blocked_reason="confirmation_required"` y `question`. El resultado trae tambien `step_results`, `partial_success` y `operation_error` (el error estructurado del paso que fallo, con sus candidatos).
- **Objetivo bloqueado:** si algun paso del plan necesita un recurso de interfaz sin calibrar, o no hay plan porque faltan precondiciones, `execute_goal` no ejecuta nada y devuelve `blocked: True` con `blocked_reason` (`ui_resources_missing` o `preconditions_unmet`), `missing` y, si existe la accion registrada, `preparation` (calibrar la aplicacion). El `Goal` queda `blocked` (`Goal.mark_blocked`), no `failed`; al volver a pedirlo con la condicion cumplida se planifica de nuevo y sigue su ciclo (`executing`, `completed` o `failed`). `HTNManager` hace lo mismo cuando las precondiciones de sus reglas no se cumplen.
- Entrega al sistema de aprendizaje el resultado de cada plan, paso y objetivo ya contrastado con el sistema; las duraciones de las acciones las anota el observador del registro. `execute_goal(..., optimize=False)`: la optimizacion del plan esta apagada por defecto.
- `main.py` lo usa para los objetivos, a traves de `UnifiedExecutor.execute_goal` (seccion 5.4); los comandos `[CMD: ...]` siguen yendo directos al registro.

#### `input/keyboard.py` y `input/mouse.py`

- **Teclado** (acciones registradas con efectos y coste, sin precondiciones; todas por el contrato de escritorio, con teclas logicas: `primary_modifier` es Ctrl en Windows y Cmd en macOS): `type_text(text, interval, field_id, window_id)`, `press_key`, `execute_hotkey` (por el registro las teclas van en `combo`, su primer parametro: una lista o un texto como `ctrl+c`), `copy_text`, `paste_text`, `cut_text`, `select_all`, `navigate_tab`, `navigate_enter`, `switch_window` (Alt+Tab o Cmd+Tab), `close_window` (cierre ordenado de la ventana en primer plano; Alt+F4 solo como respaldo en Windows, en macOS falla si la ventana no se deja cerrar; destructiva) y `open_start_menu` (falla fuera de Windows). Con `window_id` comprueban que esa ventana tiene el foco antes de teclear. Sin el, se niegan si delante esta la ventana del propio JARVIS (`src/desktop/own_window.py`): escribir ahi le hablaria a el, y copiar o cerrar lo apagaria. Se libran las teclas que atiende el sistema y no la ventana: cambiar de ventana, el menu Inicio, el volumen, impr pant y los bloqueos. En el editor desde el que corre (VS Code) si escriben, pero no lo cierran. `execute_hotkey` rechaza los atajos que cierran (Alt+F4, Cmd+Q), porque cerrar pregunta antes, y en macOS Control con una letra se manda como Cmd. Si el sistema no acepta la entrada (sin permiso, sesion bloqueada, un programa de Windows abierto como administrador) lanzan un error con el motivo. En el log solo queda la longitud del texto tecleado. `pyautogui` solo se usa de respaldo cuando el contrato dice que no soporta la operacion.
- **Raton:** `move_to_position(x, y)`, `click_element(button, count)` (mueve el puntero al destino, lee su posicion real, comprueba la ventana y el control bajo el puntero y aborta sin clic si supera la tolerancia medida; `count` de 1 a 3 para doble y triple clic), `scroll_at_position(x, y, clicks)` y `drag_between(x1, y1, x2, y2, button)` (verifica el origen igual que un clic y arrastra con `drag_pointer` del contrato, que suelta el boton aunque el arrastre falle). Se registran como `move_mouse`, `click_mouse`, `scroll_mouse` y `drag_mouse`, cada una con su capacidad (`mouse.move`...) y su efecto.

#### `capture_actions.py` - capturas y vision como acciones

`capture_screen(monitor_num)` (la misma numeracion que "abre X en la pantalla 2"; sin numero, la pantalla de la ventana activa), `capture_application_window(app_name)` y `capture_region(x, y, width, height)` capturan por el contrato de escritorio, guardan un PNG en la carpeta `JARVIS` de Imagenes (en la temporal si no la hay), lo dicen y devuelven su ruta y su tamano; una captura vacia o denegada (sin permiso de grabacion de pantalla, ventana protegida) falla y no deja fichero. `detect_screen_elements(image_path, application)` y `verify_screen_state(expected_state, application)` llaman al modelo de vision. El planificador no las ve (`planner_enabled=False`).

## 8. Planificacion (`src/hands/planner/`)

Implementa la arquitectura objetivo (Goal -> HTN/Planner -> Plan -> Executor -> verificacion). `main.py` la usa para los objetivos que detecta el cerebro (via A, a traves de `UnifiedExecutor.execute_goal`; ver seccion 2). Este paquete no depende de librerias externas.

### Como encajan las piezas

```
Goal (node.py)
 |-- Via A (la de main.py): UnifiedExecutor.execute_goal(goal) -> Executor.execute_goal(goal)
 |      -> Planner.plan(goal, estado) -> PlanningResult (lista de nodos)
 |           '-- si el catalogo de nodos no tiene con que: hojas de HTNManager.decompose_goal
 |      -> Executor.execute_plan(plan) -> por nodo: precondiciones, accion, verificacion, efectos
 |
 '-- Via B (solo desde codigo y tests): HTNBrainIntegration.process_goal_through_htn(goal)
        -> HTNManager.decompose_goal(goal) -> jerarquia de Task
        -> TaskExecutor.execute_task(task) -> ActionRegistry o Executor
```

### Ficheros

| Fichero | Que hace |
|---|---|
| `node.py` | Modelo de datos comun: `Node`, `Goal`, `Task`, `WorldState`, `NodeType` (intention, goal, task, action, condition, state, resource, application, ui_element, result, plan), `TaskStatus`. `Goal.is_achieved(estado)` dice si el objetivo ya se cumple; `Goal.get_required_capabilities()` da las capacidades necesarias segun el tipo (navigate, open_application, search...). `application_state_key(nombre)` es la unica forma de nombrar una aplicacion en los hechos de estado ("Bloc de notas" -> `bloc_de_notas_open`); `atom_state_changes(hecho)` da un hecho y sus contrarios (`x_open` pone `x_closed` a falso); `apply_declared_effects(estado, efectos)` aplica los efectos de un paso a una copia del estado (lo usan el planificador para simular y el ejecutor para anotar lo confirmado). |
| `preconditions_effects_types.py` | Contrato comun de condiciones y efectos; no depende de ningun otro modulo. `Condition` (`ConditionType`: state_equals, state_exists, application_open, ui_element_calibrated, composite_and/or...) y `Effect` (state_set, state_increment, application_open/close, ui_element_calibrate...). `evaluate_condition(condicion, estado)` es la unica implementacion de las condiciones tipadas (`Condition` o diccionario con `type`): el registro de acciones, los nodos, el gestor, el planificador y los dos ejecutores delegan en ella. `unmet_conditions(condiciones, estado)` dice cuales no se cumplen y por que (`false`, `missing`, `invalid`). `apply_effects(efectos, estado)` aplica todos los efectos o ninguno (lanza `ValueError`) sin tocar el estado de entrada. Lo que no se entiende es falso; un efecto de tipo desconocido no cambia nada. |
| `preconditions_effects.py` | `PreconditionsEffectsManager` (`get_preconditions_effects_manager()`): crea condiciones y efectos, verifica las precondiciones de una accion y aplica sus efectos. |
| `graph.py` | `StateGraph` y `AdvancedStateGraph` (con cache): grafo de estados y busqueda de rutas (A*, Dijkstra, BFS, DFS, voraz) sobre copias del estado, sin ejecutar nada. `find_route(...)` -> `RouteResult`. Una arista lleva coste, condiciones y efectos (texto, diccionario u `Effect`); sus efectos se aplican todos o ninguno. Entre dos nodos con aristas paralelas se usa la transitable mas barata. `GraphBuilder.build(nodos, dominio, heuristica, aristas_declaradas)` construye sobre copias de los nodos, sin tocar el catalogo. Exportar/importar grafo en JSON o pickle (no cargar pickles de origen no fiable). |
| `heuristic.py` | Heuristicas para A* (`HeuristicType`: goal_distance, capability_based, state_similarity, manhattan, euclidean, uniform, zero). Siempre devuelven un numero finito y positivo. La que usa el planificador por defecto es constante, asi que A* se comporta como Dijkstra. |
| `planner.py` | `Planner.plan(goal, estado, nodos)` -> `PlanningResult`. Usa A* si hay grafo y si no un planificador determinista que busca, para cada capacidad que necesita el objetivo, el mejor nodo ejecutable (coste, tasa de exito, aplicacion abierta, recurso calibrado). Sin nodos propios usa 9 nodos fijos de Chrome y el conocimiento de aplicaciones. Tambien: `validate_plan`, `replan`, `plan_with_htn_integration`, validacion de recursos de interfaz y requisitos de calibracion. **No ejecuta.** |
| `htn_manager.py` | `HTNManager` (`get_htn_manager()`): descompone un `Goal` en tareas segun su tipo (navigate, navigate_stream, open_application, close_application, search, parallel_tasks), las ordena por dependencias y las ejecuta con `TaskExecutor`. El primer fallo detiene la jerarquia. `decompose_goal` es tambien de donde salen los pasos del plan de respaldo del `Planner`. |
| `task_executor.py` | `TaskExecutor` (`get_task_executor()`): ejecuta una `Task` a traves del `ActionRegistry` o delegando en el `Executor`. Exige confirmacion explicita de exito. Modos secuencial, paralelo, condicional y con alternativa. El timeout se comprueba al terminar, no interrumpe. |
| `application_integration.py` | `ApplicationKnowledgeIntegrator` (`get_application_knowledge_integrator()`): convierte el catalogo de aplicaciones en nodos (`app_<app>`, `<app>_<capacidad>`, `<app>_<elemento>`) y responde que aplicaciones tienen una capacidad. Se crea al arrancar `Brain`. |
| `planning_capabilities.py` | `PlanningCapabilityService` (`get_planning_capability_service()`): que capacidades de una aplicacion se pueden planificar ahora. Exige capacidad declarada, accion registrada y habilitada, capacidades del SO en `DISPONIBLE` y, si actua sobre la interfaz, recursos calibrados vigentes para la ventana. Lo que dice el SO vale 30 s, asi que un permiso concedido con JARVIS en marcha se nota. Motivos estables cuando falta algo: `action_missing`, `permission_missing`, `os_capability_unavailable`, `element_not_calibrable`, `not_inferable`. `ui_relation(app, window_id)` une los recursos calibrados y los elementos del mapa navegable con la accion que los pulsa y el estado al que llevan, sin copiar registros. |
| `learning_system.py` | `LearningSystem` (`get_learning_system()`, uno por proceso): lo que tarda de verdad cada accion en cada aplicacion corrige su coste declarado. Un coste cambia solo con 5 ejecuciones buenas nuevas, poco a poco, como mucho un 20 % y sin contar fallos; cada cambio queda anotado y `revert_cost_adjustment(clave)` lo deshace. Lo aprendido en una aplicacion no pasa a otra. Se guarda en `data/learning_costs.json` (solo sumas) y el planificador lo suma al coste de una copia de sus nodos, nunca al catalogo. |
| `optimization.py` | `OptimizationManager`: cache de planes, quita pasos redundantes y elige alternativas sobre un `Planner`. |
| `optimization_config.py` | Configuracion tipada de la optimizacion. No la usa ningun codigo. |
| `goal_state_mapper.py` | Convierte un `Goal` y el estado en nodos y aristas del grafo. No lo usa ningun codigo. |
| `planner_integration.py` | `GraphPlannerIntegration`: otra forma de planificar con el grafo. No la usa ningun codigo. |
| `__init__.py` | Reexporta todo; carga los submodulos al primer uso para evitar importaciones circulares. |

### Solo se planifica lo que se puede ejecutar

`Planner.plan()` con su catalogo propio y `build_application_aware_plan` planifican sobre una copia de los nodos sin las capacidades de aplicacion que no tienen accion registrada o soporte del SO (`ApplicationKnowledgeIntegrator.split_plannable_nodes`). Las que se quedan fuera van en `PlanningResult.metadata["capabilities_missing"]` con su motivo. El paso de una capacidad con accion real lleva el nombre de esa accion y los parametros que acepta (`open` -> `open_application(app_name=...)`). El catalogo declarativo (`available_nodes`, trazabilidad) no se filtra, y lo que solo depende de la ventana actual se comprueba al ejecutar. Consultas: `get_plannable_application_capabilities`, `explain_missing_capability`, `get_application_ui_relation`.

### Que plan se entrega

- Para abrir o cerrar una aplicacion solo valen los nodos de esa aplicacion (el destino se resuelve en el catalogo: "Google Chrome" y "chrome" son la misma) y los que no son de ninguna. Un paso propio sin accion registrada no entra.
- `validate_plan(plan, goal, estado)` simula los efectos declarados paso a paso y devuelve `{valid, errors, goal_reached}`; cada error dice el paso y el tipo (`precondition`, `dependency`, `action`, `parameters`). Un plan vacio o que no demuestra llegar al objetivo se devuelve `FAILED` con el motivo en `warnings`, no como plan.
- Cada paso lleva `step_index`, `plan_id`, `goal_id`, `dependencies`, `capability`, `action_category` y, si viene de A*, `transition`. `PlanningResult.to_dict()` se puede guardar en JSON.
- Con grafo (`configure_astar_planning`), A* busca la ruta de menor coste desde el nodo de estado inicial hasta el nodo del objetivo; si no hay ruta, se agota el limite de iteraciones o algun paso no tiene accion registrada, se usa el plan determinista y `metadata["fallback_reason"]` dice por que. `metadata` lleva tambien `route`, `iterations`, `search_time` y `plan_cost`.
- **Calibracion solo cuando hace falta:** si un paso necesita un recurso de interfaz que no esta calibrado ni tiene alternativa, la aplicacion esta en el catalogo, `ApplicationManager.get_calibration_status` dice que le falta calibracion y existe la accion `calibrate_application_ui`, el plan antepone a ese paso un paso `calibrate_<app>` (uno por aplicacion; los pasos que lo necesitaban dejan de estar pendientes y dependen de el). Si no se puede, el paso sigue marcado `ui_resolution_required` y el ejecutor bloquea el objetivo. Si la calibracion falla, el plan se detiene ahi.
- **Plan desde el metodo HTN:** si el plan por nodos no sale, no se le dieron nodos propios y el catalogo de nodos no tiene con que planificar (`_htn_fallback_applies`: navegar a una direccion, o abrir/cerrar una aplicacion que el catalogo conoce pero que no declara esa capacidad, como las descubiertas en el equipo), `_plan_from_htn` usa las hojas de `HTNManager.decompose_goal`: cada hoja con accion registrada es un paso (`open_application`, `close_application`, `navigate_to_url`), el plan se valida como cualquier otro y lo ejecuta el `Executor`. No rodea precondiciones: si la aplicacion declara la capacidad y su plan no sale, el objetivo queda bloqueado. Una aplicacion que el catalogo no conoce no se planifica.
- **Restricciones del objetivo:** un objetivo de abrir una aplicacion con `constraints` `monitor=N` o `window=maximized` lleva despues de abrirla (o como unico plan, si el estado que recibe ya la da por abierta) un paso `move_application_to_monitor` y otro `maximize_or_restore_application` (`_with_constraint_steps`; pasar dos veces el plan no los repite). `validate_goal` rechaza un objetivo que da dos valores distintos a la misma clave.
- `replan(goal, estado, plan_fallido, indice)`: no replanifica un objetivo caducado o abortado; busca otro nodo ejecutable de la misma capacidad o categoria y de la aplicacion del objetivo cuyas precondiciones se cumplan (`metadata["partial_replan"]` verdadero: mismo plan con ese paso cambiado). Si no lo hay, planifica entero desde el estado actual (`partial_replan` falso) y lo rechaza si empieza por el paso que acaba de fallar.

### Limitaciones conocidas

- Con el catalogo actual los planes son cortos: abrir o cerrar una aplicacion, abrir una direccion, y los pasos de mover y maximizar de las restricciones. A* y el determinista dan el mismo plan.
- De las reglas HTN acaban en una accion registrada `open_application`, `close_application`, `navigate` y `navigate_stream` (una hoja cada una, con `metadata["action"]`); navegar exige `browser_available` en el estado, que anota `Executor.execute_goal`. `search` y `parallel_tasks` no tienen accion: sus hojas quedan marcadas `action_unmapped` y la jerarquia falla de forma explicita.
- Hay varias implementaciones paralelas: tres ejecutores (`src/tools/executor.py`, `src/hands/actions/executor.py`, `task_executor.py`) y dos formas de planificar con grafo.
- Las condiciones tipadas y los efectos tienen una sola implementacion, pero cada modulo sigue leyendo a su manera los hechos de texto: el ejecutor deriva algunos del estado de las aplicaciones (`application_open`, `application_available`...), el planificador y HTN entienden `not x`, y el grafo entiende `clave:valor` y evalua con sus propias reglas los diccionarios que no le llegan del planificador. El planificador no ve los hechos genericos que el ejecutor deriva al evaluar.
- `src/memory/conversation.py` tiene su propia copia simplificada de `Node`, `Goal` y `Task`, que no es compatible con la de `node.py`.

## 9. Memoria (`src/memory/`)

`from src.memory import ...` exporta todo lo de `storage.py` y `entity_resolver.py`, y dos nombres de compatibilidad: `Memory` (= `ConversationMemory`) y `Storage` (= `JSONStorage`). Importar el paquete ya no crea nada: `get_entity_resolver()` crea el resolutor compartido la primera vez que se pide, sobre el `MemoryManager` global (`data/memory/`).

### `storage.py` - persistencia

- `JSONStorage(carpeta)`: un fichero por tipo de memoria (tabla en `docs/readme/README_DATA.md`). Si recibe la ruta de un fichero `.json`, exista o no, usa su carpeta.
  - **`save()` no reemplaza, fusiona:** las listas se amplian, las entidades se actualizan por `id` y los diccionarios se mezclan. Escribe de forma atomica (temporal + `os.replace`). Si el fichero que habia no se puede leer, guarda antes una copia exacta (`<fichero>.corrupto-<fecha>`); si no puede copiarlo, no escribe y devuelve `False`.
  - `replace()` escribe el contenido tal cual (lo usa el vaciado).
- `MemoryManager` (`get_memory_manager()`, carpeta `data/memory/`) con cache en memoria (5 minutos):
  - Entidades: `save_entity` (upsert atomico; con un `entities.json` invalido guarda una copia del original, recupera sus entidades completas y escribe una lista valida; si la escritura falla devuelve `False` y la cache no muestra la entidad como guardada), `get_entity`, `get_entities_by_type`, `find_entities`.
  - Conversacion: `add_conversational_memory`, `get_conversational_memory`.
  - Estado del mundo: `update_world_state`, `get_world_state`, `save_world_state`.
  - Planes, ejecuciones y estadisticas de aprendizaje.
  - Preferencias: `save_user_preference`, `update_user_preference`, `get_user_preferences`, `learn_user_preference`. El usuario unico es `DEFAULT_USER_ID` (`default_user`); cada usuario solo ve las suyas. `learn_user_preference(usuario, entidad, "resolution", exito)` sube la confianza y cuenta un uso con cada acierto; un fallo la baja mas de lo que la sube un acierto y no cuenta como uso.
  - Atributos de entidades y `export_memory`.
  - `clear_memory()` vacia todo menos el catalogo de entidades (`entities.json` nunca se vacia desde aqui); con un tipo, solo ese.
- `valid_http_url(valor)` devuelve la URL si es http o https, con dominio y sin espacios; `resolve_entity_to_url(entidad)` devuelve la URL guardada en la entidad solo si pasa esa regla. No se fabrica ninguna URL a partir del nombre.
- Clases de datos: `Entity`, `ConversationalMemory`, `WorldState`, `Plan`, `ExecutionRecord`, `LearningStat`, `UserPreference`, `EntityAttribute`.

**Catalogo inicial:** `data/knowledge/catalogo_inicial.json` viaja con el codigo con las aplicaciones y paginas mas comunes. `MemoryManager()` lo lee por debajo de `entities.json`, sin escribirlo: lo que el usuario cambia manda y se guarda en `entities.json`, que es de cada equipo y no esta en git.

**Un fichero que no se puede leer** (`src/core/atomic_write.py`, `set_aside_unreadable`): si esta estropeado se aparta como `<nombre>.corrupto-<fecha>` y se empieza de nuevo; si el sistema no deja leerlo en ese momento (antivirus, nube), se deja como esta y no se guarda encima en toda la sesion. Vale para los costes aprendidos, el perfil de uso, la memoria predictiva, las correcciones de voz, los aliases aprendidos y el historial.

### `conversation.py` - `ConversationMemory` (la `Memory` de `main.py`)

- **Aliases:** al crearse carga los estaticos de `config/command_aliases.json` (una sola vez por proceso, con un indice por texto normalizado) y los aprendidos de `data/jarvis_learned_aliases.json`.
  - `get_alias(texto)` devuelve el comando de la frase o `None`. Ignora mayusculas, tildes, puntuacion y la palabra "jarvis", y consulta primero los aprendidos. Siempre devuelve un nombre de comando, nunca un objetivo.
  - `save_alias(texto, comando)` aprende una frase nueva y la guarda de forma atomica. Rechaza frases vacias y comandos que no sean un nombre de accion simple.
- **Historial:** `save_conversation(usuario, respuesta, goal, plan, resultado)` anade el turno y reescribe `data/conversational_memory.json` completo y de forma atomica, con los ultimos `max_history_length * 2` mensajes. Si `respuesta` esta vacia no guarda nada; por eso lo que oye `Ear` por si solo no se guarda. `get_conversation_history()` devuelve el historial sin entradas duplicadas y `clear_history()` lo vacia.
- `parse_user_input(texto)`, `create_plan_from_goal`, `record_command_usage` y otros metodos de la primera version no los llama nadie: el camino real es `Brain`.
- **`DomainMemory`:** carga `data/knowledge/entities.json`, `applications.json` y `capabilities.json`, y lee y guarda `data/user_preferences.json`.
- Incluye copias simplificadas de `Node`, `Goal`, `Task`, `NodeType` y `TaskStatus` (las usa `prediction.py`). No son las mismas clases que las de `src/hands/planner/node.py`.

### `entity_resolver.py` - `EntityResolver`

`resolve_entity(texto, contexto, tipo)` -> `EntityResolutionResult` (entidad, confianza, metodo, alternativas, `is_ambiguous`, `is_resolved`). Sin texto no busca nada. Orden, gana el primer paso que encuentra algo:

1. Catalogo global de aplicaciones (`ApplicationManager`): metodo `catalogo_global_aplicacion`, confianza 1.0.
2. Nombre igual al texto; si no hay, alias; si no hay, etiqueta (`exact_match`). No busca dentro de las propiedades.
3. Mencion (`mention_match`, confianza 0.9): el nombre o un alias de tres letras o mas aparece en la frase como palabras completas ("cierra chrome"). Si la frase nombra dos cosas distintas, no decide.
4. Parecido (`fuzzy_match`, umbral 0.7).
5. Propiedades (`property_match`): `url`, `username`, `channel`, `domain`.
6. Si no encuentra nada, una entidad temporal (`temporary_creation`, confianza 0.5), que no cuenta como resuelta.

Con varias candidatas:

- Dos registros de la misma aplicacion ("Chrome" y "Google Chrome") cuentan como uno.
- Decide la evidencia, por este orden: preferencia aprendida (confianza mayor de 0.7 y al menos 3 aciertos), `preferred_entities` de las preferencias del contexto, entidades recientes y la mas nombrada en las ultimas cinco conversaciones (`context_disambiguation`).
- Sin evidencia, gana la que supere a la segunda en 0.05 o mas de confianza. Si no, el resultado es ambiguo (`is_ambiguous`) y quien lo recibe no debe actuar.

Resolver no escribe nada. `learn_from_resolution(resultado, acierto)` solo aprende de una entidad resuelta y con un resultado observado, y lo guarda en `user_preferences.json`, nunca en el catalogo. `resolve_url(url)` busca por URL guardada, por dominio y por el canal de la URL si es el nombre o un alias de una entidad; una URL desconocida da una entidad temporal (`url_parsing`). Lo usa `Brain`.

### `application_usage.py` - perfil de uso

`get_usage_profile()` -> `ApplicationUsageProfile`: que aplicaciones se usan mas, cuando y hace cuanto. Sirve para reconocer mejor sus nombres al oirlos; nunca abre nada.

- **Que cuenta:** lo que se le pide a JARVIS que abra y se abre de verdad, salvo que el usuario lo haya parado; el tiempo que cada aplicacion del catalogo pasa en primer plano, **solo si el usuario lo activa** ("activa el perfil de uso"). `ForegroundObserver` mira cada 5 s que programa esta delante; lo que no esta en el catalogo, una pagina web o el equipo suspendido no cuentan.
- **Que se guarda** (`data/application_usage.json`, solo en este equipo): sumas por aplicacion (veces, segundos, horas, dias de la semana y fechas), nunca titulos de ventana, documentos, direcciones ni procesos. Lo que lleva 90 dias sin usarse se olvida.
- **Que se dice:** `priority(id, hora)` va de 0 a 1 y es `None` con menos de 3 aperturas (o media hora de uso) en 2 dias distintos. Pesan los dias de uso, lo reciente (la mitad cada 14 dias) y la hora.
- **Control:** activar, parar (no se anota nada, tampoco lo que se pide abrir), consultar y borrar, por voz (seccion 5.4). Borrarlo quita tambien los costes aprendidos, que dicen cuantas veces se ha abierto cada aplicacion. Mientras se mide se guarda cada cinco minutos, y al salir.

### `prediction.py` - memoria predictiva

`EnhancedPredictionMemory` (`get_prediction_memory()`, una por proceso). `main.py` no la usa.

- `record_command(comando, exito)` y `record_goal_execution(...)` guardan lo ejecutado en `data/prediction_memory.json`: el comando, como fue y cuando, nunca las ventanas abiertas. Un fichero ilegible se copia aparte antes de escribir encima.
- `predict_goal_from_input(texto, estado)` predice un objetivo, o ninguno si nada lo sugiere. Lo que mas se usa va aparte (`frequent_entities`), como pista y nunca como destino de la frase.

## 10. Nucleo, escritorio y experimental

### 10.1 Nucleo (`src/core/`)

| Fichero | Que hace |
|---|---|
| `config.py` | Configuracion (seccion 11). |
| `log.py` | Sistema unico de logs (seccion 11). |
| `startup_check.py` | Si se puede arrancar y que falta en este equipo (seccion 2). Al cargarse solo usa la biblioteca estandar. |
| `atomic_write.py` | `write_text_atomic`, `write_bytes_atomic` y `set_aside_unreadable`: ficheros de datos que nunca quedan a medias ni se pisan si no se pudieron leer. |
| `deadline.py` | `call_with_deadline(funcion, segundos)`: pone limite a una llamada que no lo tiene. |
| `operation_errors.py` | Errores estructurados comunes y redaccion de datos sensibles (`redact_text`, `redact_evidence`). |
| `ui_element_model.py` | Modelo comun de elemento de interfaz (abajo). |
| `test_result_categorizer.py` | `TestResultCategorizer` cuenta resultados de pruebas en cuatro categorias que nunca se suman entre si: `SIMULADO`, `UNIT_MOCKS`, `INTEGRACION_OS` y `APERTURA_GUI`. |
| `ollama_server.py` | Arranque y cierre del servidor local de Ollama (abajo). Lo usan `main.py` y los tests que necesitan Ollama real. |

`ollama_server.py`:

- `ensure_ollama_server(host=None, timeout=30, command=None, watch=True, register_atexit=True)` -> `OllamaServer`. La direccion sale de `host` o de `OLLAMA_HOST` (por defecto `http://127.0.0.1:11434`), con la misma regla que el cliente `ollama`. Si el servidor responde (`GET /api/version`), lo reutiliza con `started_by_us=False` y nunca lo cierra. Si no responde y la direccion es local, ejecuta `<ollama> serve` sin shell y sin ventana de consola en Windows, con `OLLAMA_HOST` = `host:puerto`, guarda su salida en un fichero temporal y espera, sin pausa fija, a que responda. Si la direccion no es local, no encuentra el ejecutable o el servidor termina o no responde en `timeout`, lanza `OllamaServerError` con el motivo y la salida de `ollama serve`.
- El ejecutable se busca en el PATH y, si no esta, en la instalacion por usuario de Windows (`%LOCALAPPDATA%/Programs/Ollama`).
- `OllamaServer.stop()` cierra el servidor y todos sus procesos hijos (los runners que cargan modelos), el vigilante y el fichero de salida, solo si `started_by_us`; es idempotente. Antes de terminar un proceso comprueba su PID y su hora de creacion, para no cerrar nunca un proceso que haya reutilizado el PID. `is_running()` indica si el servidor sigue disponible.
- Un servidor arrancado aqui se cierra tambien al salir del interprete (`atexit`) y, si el proceso que lo arranco muere sin poder limpiar, lo cierra el vigilante: `python -m src.core.ollama_server --watch ...`, un proceso aparte que cada segundo comprueba que su creador sigue vivo.
- `list_models(host)` y `missing_models(pedidos, instalados)` dicen que modelos hay. `server_responds(host)`, `resolve_host(host)`, `is_local_host(url)` y `find_ollama_executable()` son las piezas que usa. Las comprobaciones de salud no pasan por el proxy del sistema. Nunca descarga modelos.

`ui_element_model.py`:

- `UIElementData` (pydantic): `name`, `type`, `description`, `text`, `bbox`, `center`, `coordinates`, `screen`, `interactive`, `visible`, `enabled`, `actions`, `identifier`, `confidence`, `calibrated`, `classification`. Metodos: `is_calibrated()`, `has_valid_geometry()`, `matches_name()`, `to_dict()`/`from_dict()`.
- `ui_elements_from_any(datos)` -> lista de `UIElementData`: lee cualquiera de los formatos de elementos que conviven (diccionario por nombre de `data/knowledge/applications.json` y de `ui_knowledge`, lista de diccionarios de las entidades, lista de `UIElement` del catalogo). Lo que el modelo no tiene (`calibration_strategy`, `alternatives`...) queda en `calibration_data`. No modifica el origen.
- `normalize_element_type(tipo)`: convierte el tipo libre del modelo de vision en `input`, `address_bar`, `field`, `text`, `element`, `button`, `link`, `menu`, `checkbox`, `radio`, `select` o `toolbar` (desconocido -> `element`).
- `classify_element(...)` -> `ElementClassification`: `offscreen` > `disabled` > `uia_actionable` > `text_label` > `container` > `visual_interactable_candidate` > `static_content`/`unknown`. Solo `uia_actionable` (patron de accion de UI Automation, habilitado y visible) acredita que el control se puede usar.

### 10.2 Escritorio (`src/desktop/screen_manager.py`)

`get_screen_manager()` -> `ScreenManager`, la fuente de verdad de la configuracion de pantallas.

- **Al crearse:** activa el modo DPI por monitor (Per-Monitor V2) y enumera los monitores con Win32. Cada `MonitorInfo` tiene rectangulo, tamano, principal o no, DPI efectivo, `scale_factor`, `index` (desde 0) y `monitor_id` (desde 1). Orden: primero el principal, despues por posicion; `s1` es siempre el principal.
- **Coordenadas:** pixeles nativos del escritorio virtual, sin resoluciones ni desplazamientos fijos.
- **Metodos:** `refresh_monitors()`, `get_monitor(n)`, `get_primary_monitor()`, `get_monitor_by_point(x, y)`, `get_monitor_for_window(ventana)`, `get_active_monitor()`, `move_window_to_monitor(titulo, n)`, `capture_monitor(n)` (PNG temporal), y funciones de Chrome (`open_chrome_on_monitor`, `close_chrome`, `get_chrome_windows`). Funciones de modulo: `get_monitor_info(n)`, `get_monitor_setup()`.
- **macOS:** los monitores y las ventanas se leen por el contrato de escritorio (`platform_macos.py`). Los monitores van en puntos y numerados de izquierda a derecha, que es la numeracion con la que se mueven alli las ventanas. `config.json` solo se usa si el sistema no contesta.

#### `monitor_topology.py` - modelo de topologia de monitores

`get_current_topology()` reenumera siempre los monitores por el contrato de plataforma (`src/desktop/platform_contract.py`) y construye un `MonitorTopology`; nunca reutiliza dimensiones historicas. Si el adaptador no puede enumerar levanta `TopologyUnavailableError`.

- **Datos:** `displays`, `fingerprint` (sha256 de identificador, geometria, resolucion, escala, DPI, rotacion, principal y espacio de coordenadas, independiente del orden de enumeracion) y `platform`.
- **Consultas:** `get(display_id)`, `primary()` (el marcado por el SO o el que contiene el origen 0,0; nunca el primero de la lista), `display_for_point`, `display_for_rect` (mayor area de interseccion), `display_for_window` (monitor declarado por el SO o mayor interseccion), `virtual_bounds()`.
- **Relaciones espaciales:** `relations(display_id)` devuelve los monitores a la izquierda, derecha, arriba y abajo: el otro monitor empieza donde acaba este (tolerancia de 2 unidades para redondeos) y comparte franja real en el otro eje; las listas van ordenadas por distancia entre centros.
- **Orden y numeracion:** `visual_order()` ordena por centro de izquierda a derecha y, en la misma columna, de arriba a abajo; `visual_number(display_id)` da el numero 1..N que usan las referencias habladas.
- **Clasificacion:** `largest()`/`smallest()` (empates dentro del 1%, desempate por area en pixeles fisicos), `portrait_displays()`, `landscape_displays()`, `central_displays()` (monitores que no son extremo; prioriza el centrado horizontal y, si ninguno cumple, el vertical) y `rightmost_non_primary()`.
- **Serializacion:** `to_dict()` exporta huella, plataforma, numero de monitores, limites del escritorio virtual y, por monitor, su `to_dict()` con numero visual y relaciones.
- **Cambios:** `diff_topologies(anterior, actual)` -> `TopologyChange` con monitores anadidos, quitados y campos modificados (geometria, area de trabajo, tamano de pixel, escala, DPI, rotacion, principal). `TopologyWatcher` fija una referencia con `baseline()`, la compara con `check()` (incluye los eventos recibidos del SO) y ofrece `assert_unchanged(fingerprint)`, la comprobacion obligatoria antes de una accion espacial; `start()` solo activa un listener del SO si el adaptador lo ofrece.
- **Politicas del mismo modulo:** `resolve_monitor_reference(texto, topologia, current_display_id)` resuelve referencias habladas (direccion, centro, tamano, orientacion, principal, "la otra", numero visual, nombre del monitor, relativas al actual) y devuelve `resolved`, `ambiguous` con candidatos o `not_found`; nunca adivina. `TargetMonitorPolicy` aplica la politica de producto y `TestMonitorPolicy` la de pruebas (monitor no principal mas a la derecha por geometria real).

### 10.3 Experimental (`src/experimental/`)

Modulos que el flujo normal de JARVIS no usa. Ninguno se importa al arrancar y ninguno crea hilos al importarse: `OptimizationSystem` solo se crea al llamar a `get_optimization_system()`.

| Grupo | Modulos |
|---|---|
| Logs avanzados (sustituidos por `src/core/log.py`) | `advanced_logger.py` (cola asincrona y SQLite; ya no crea ficheros `.log` propios), `jarvis_logging_system.py` (fachada con predictor y panel web), `log_dashboard.py` (panel Flask; muestra datos aleatorios), `log_predictor.py`, `log_analytics.py`, `log_integration.py`, `pattern_analyzer.py` |
| Optimizacion y automejora simuladas | `optimization_system.py` (antes `src/utils/__init__.py`), `performance_optimizer.py`, `self_improvement_system.py`, `adaptive_learning_engine.py` (PyTorch), `optimization_orchestrator.py`, `performance_monitor.py`, `gestor_errores_cometidos.py` |
| Adaptacion y aprendizaje (con tests) | `contextual_adaptation_engine.py` (por defecto guarda en `data/`, ver README_DATA), `contextual_pattern_recognizer.py`, `meta_learning_system.py`, `dynamic_resource_allocator.py`, `contextual_adaptation_audit.py`, `architectural_evolution_manager.py` |
| Monitorizacion y recuperacion (sin uso) | `alert_system.py`, `health_checker.py`, `health_monitor.py`, `metrics_collector.py`, `monitoring_dashboard.py`, `error_recovery.py`, `recovery_strategies.py`, `circuit_breaker.py`, `error_dashboard.py` |
| Utilidades de ventanas (solo Windows, sin uso) | `app_utils.py` |

## 11. Configuracion y logs

### 11.1 Configuracion (`src/core/config.py`)

Carga `config/config.json` en clases de datos tipadas (la instancia global es `config`). Si el fichero falta o esta mal, avisa y usa valores por defecto; una clave con `null` vale lo que su valor por defecto y se admite el BOM que anade el Bloc de notas.

- **Por seccion:** `get_system_config`, `get_logging_config`, `get_keyboard_config`, `get_voice_config`, `get_memory_config`, `get_screen_config`, `get_timeout_config`, `get_predictive_config`, `get_calibration_config`, `get_chrome_config`, `get_element_types`.
- **Rutas:** `get_project_root`, `get_config_path`, `get_models_path`, `get_voices_path`, `get_macros_coords_path` (`data/macros_coords.json`), `get_voice_preference_path`.
- **Voz elegida:** `load_saved_voice_preference()` y `save_voice_preference(id)` sobre `data/voice_preference.json` (escritura atomica). La voz final es la guardada si existe su `.bin`; si no, la de `config.json`; si tampoco existe, `am_eric`.
- No lee variables de entorno. Las secciones de `config.json` estan en `docs/readme/README_DATA.md`.

### 11.2 Logs (`src/core/log.py`)

Un unico sistema, basado en el modulo estandar `logging`:

```python
from src.core.log import get_logger

logger = get_logger(__name__)
logger.info("Abriendo %s", nombre)
logger.warning("No se encontro %s", ruta)
logger.exception("Fallo al calibrar")   # dentro de un except: incluye la traza
```

- `setup_logging(level=None, log_file=None, console=True)` se llama una vez, en `main()`. Lee la seccion `logging` de `config/config.json`:
  - `level`: nivel minimo de la consola. La conversacion (lo que se oye y lo que JARVIS responde) se ensena siempre;
  - `log_file`: fichero que recibe todo desde DEBUG (por defecto `logs/jarvis.log`, relativo a la raiz del proyecto; rota a 5 MB y guarda 5 copias);
  - `format` y `datefmt`: formato del fichero.
- **Consola:** `12:30:01 INFO     hands.apps.applications_core: Abriendo chrome`. El prefijo `src.` se omite en los nombres.
- Las librerias ruidosas (urllib3, httpx, PIL, faster_whisper...) solo muestran avisos.
- Sin `setup_logging` (por ejemplo, en los tests) se aplica el comportamiento por defecto de `logging`: solo avisos y errores.
- **Normas:** sin `print` para diagnosticar, sin loggers propios con ficheros o bases de datos, sin mensajes de relleno. En un `except` que no relanza, se registra el error real.

## 12. Windows y macOS

El codigo comun no sabe en que sistema esta: habla con dos contratos, el de escritorio (`src/desktop/platform_contract.py`: monitores, ventanas, capturas, raton, teclado, accesibilidad) y el de lanzamiento (`src/hands/apps/platform_launch.py`), y cada sistema tiene su adaptador. Cada adaptador declara lo que puede hacer ahora mismo (`capabilities()`, `check_permissions()`): `DISPONIBLE`, `SIN_PERMISO`, `NO_SOPORTADO` o `NO_VERIFICADO`. JARVIS lo dice al arrancar y no intenta lo que no puede.

| Sistema | Estado |
|---|---|
| Windows 10/11 x64 | Es donde se desarrolla y se prueba |
| macOS (Apple Silicon e Intel) | Escrito entero, **sin comprobar en un equipo real** (`MACOS_REAL_VERIFICATION = False`) |
| Windows ARM64 y x86 | Sin comprobar |
| Linux y otros | No soportados: `main.py` lo dice y sale |

| Capacidad | Que necesita | Si falta |
|---|---|---|
| Arrancar | `numpy`, `Pillow`, `psutil`, `ollama`; en Windows, `pyautogui` y `pygetwindow` | No arranca y dice que instalar |
| Entender ordenes nuevas | Ollama con `llama3` | Solo valen las frases con alias |
| Oir | `sounddevice`, `faster-whisper`, microfono y su permiso | `--texto` |
| Hablar | `onnxruntime`, `soundfile` y el modelo de Git LFS | Voz del sistema (`pyttsx3`) o respuesta por escrito |
| Ventanas y programas | Windows: `pywin32`, `comtypes`. macOS: `pyobjc` y el permiso de Accesibilidad | La accion no se ejecuta y se dice que permiso conceder |
| Teclado y raton | macOS: permiso de Accesibilidad | Igual |
| Capturas | Windows: `dxcam` o `mss`. macOS: permiso de Grabacion de pantalla | Igual |
| Calibrar por accesibilidad | Windows: `pywinauto`, `comtypes`. macOS: permiso de Accesibilidad | Calibracion por imagen |
| Calibrar por imagen | `qwen3-vl:8b-instruct`, `opencv-python`, `pydantic`; opcionales `torch` y `paddleocr` | Solo accesibilidad |

Solo existe en Windows: paquetes del menu Inicio (AUMID), PowerShell, registro, menu Inicio con el teclado y la tabla de aplicaciones integradas en dos idiomas. Solo en macOS: bundles, LaunchServices y los permisos de privacidad, que son de la aplicacion desde la que se lanza Python (Terminal, iTerm o VS Code).

**Que viaja de un equipo a otro:** el codigo, `config/` y `data/knowledge/`, sin rutas de nadie (`scripts/datos_portables.py` lo comprueba). El catalogo aprendido (`data/memory/entities.json`), el inventario, las calibraciones, mapas, costes aprendidos, perfil de uso, conversacion y logs son de cada equipo y git los ignora.

## 13. Problemas conocidos

1. **macOS y automejora no se han comprobado de verdad.** El adaptador de macOS, la llamada a OpenAI y el manejo de VS Code estan escritos y tienen pruebas con dobles, pero no se han usado con el sistema ni el servicio reales.
2. **`search` y `parallel_tasks` no hacen nada:** sus reglas HTN no llevan a ninguna accion registrada y el objetivo falla diciendolo.
3. **Una accion en marcha no se puede cancelar por voz:** el bucle atiende una orden cada vez. `Ctrl+C` apaga JARVIS.
4. **El primer inventario puede tardar mucho** (recorre los discos locales) y, si se cierra JARVIS antes de que acabe, empieza de nuevo.
5. **Cada candidato de aplicacion se valida con PowerShell** en Windows: buscar una aplicacion que no esta en el catalogo es lento.
6. **La pronunciacion en espanol es aproximada:** los sonidos salen de reglas de ortografia propias y todas las palabras se acentuan al principio.
7. **Codigo sin uso:** los calibradores de Edge, Firefox y `apps/windows/`, `goal_state_mapper.py`, `planner_integration.py`, `optimization_config.py`, trece modulos de `src/experimental/` y varios metodos de `conversation.py`. La lista, con las pruebas de que no se usan, esta en `mejora/plan_limpieza_fase21.txt`.
8. **Piezas repetidas:** tres ejecutores (`src/tools/executor.py`, `src/hands/actions/executor.py`, `task_executor.py`) y dos `ScreenCapture` (`screen.py` y `screen_capture.py`), todos con usuarios.

## 14. Como mantener este documento

- Describe solo el comportamiento actual y comprobable del codigo. No anotes fases, unidades del roadmap, fechas ni historial: eso va en `mejora/`.
- Cuando cambies un modulo de `src/`, actualiza su apartado. Si corriges un problema de la seccion 13, quitalo de la lista.
- Escribe sin tildes ni enes.
- Todo el proyecto es ASCII puro. Si una cadena del codigo necesita un caracter acentuado para funcionar (por ejemplo, vocabulario que reconoce lo que dice el usuario), se escribe con escape: `"s\u00ed"`.
- No incluyas numeros de linea ni recuentos de lineas: se desactualizan enseguida.
- Si mueves o creas un modulo, actualiza el arbol de la seccion 4 y la seccion del paquete.
