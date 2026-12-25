"""Punto de entrada principal del sistema Jarvis.

``python main.py`` escucha por el microfono. ``--texto`` lee las ordenes del
teclado (sin microfono) y ``--sin-inventario`` arranca sin lanzar el primer
escaneo del disco.
"""

import argparse
import os
import re
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Sequence, Tuple

from src.core.startup_check import (
    collect_startup_findings,
    dependency_error_message,
    early_exit_reason,
    log_startup_findings,
)

_MOTIVO_DE_SALIDA = early_exit_reason()
if _MOTIVO_DE_SALIDA:
    sys.exit(_MOTIVO_DE_SALIDA)



def _activar_dpi_por_monitor() -> None:
    """En Windows, coordenadas reales en cada monitor aunque tengan escalas distintas.

    Antes de los demas imports: pyautogui pide otro modo al cargarse y Windows
    solo hace caso a la primera peticion del proceso.
    """
    if sys.platform != "win32":
        return
    import ctypes

    try:
        if not ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # Per-Monitor V2
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):  # Windows anterior a 2017
        ctypes.windll.user32.SetProcessDPIAware()


_activar_dpi_por_monitor()

# Antes de importar el oido: huggingface_hub lee esta variable al cargarse.
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

try:
    from src.automejora.ciclo import handle_voice_order
    from src.brain import Brain
    from src.brain.clarification import get_clarification_channel, is_affirmative
    from src.core.config import get_predictive_config, get_project_root, get_voice_config
    from src.core.log import get_logger, setup_logging
    from src.core.ollama_server import OllamaServerError, ensure_ollama_server
    from src.ear import Ear
    from src.hands.actions.action_preflight import preflight_action
    from src.memory import Memory
    from src.memory.storage import without_dictation
    from src.tools.executor import get_executor
    from src.tools.usage import record_action_outcome, save_learned, start_usage_observer
except ImportError as _exc:
    sys.exit(dependency_error_message(_exc))

try:
    from src.mouth import Mouth

    MOUTH_IMPORT_ERROR = ""
except Exception as _exc:  # tambien OSError: soundfile sin su libreria nativa
    Mouth = None
    MOUTH_IMPORT_ERROR = str(_exc) or type(_exc).__name__

logger = get_logger("jarvis")
# El recorrido del disco avisa en cada carpeta: va al fichero de log y no a la consola, donde taparia la conversacion.
inventario_logger = get_logger("jarvis.inventario")
_SEGUNDOS_ENTRE_AVISOS = 30.0

_FRASES_DE_CAMBIO_DE_VOZ = (
    "cambia la voz", "cambiar la voz", "cambia voz", "cambiar voz", "usa la voz", "usar la voz",
    "pon la voz", "pon voz", "utiliza la voz", "utilizar la voz", "cambia a la voz", "cambiar a la voz",
)


# ============================================================================
# VOZ
# ============================================================================


def _normalize_voice_text(text: str) -> str:
    if not text:
        return ""
    value = text.lower().strip()
    value = (
        value.replace("\u00e1", "a")
        .replace("\u00e9", "e")
        .replace("\u00ed", "i")
        .replace("\u00f3", "o")
        .replace("\u00fa", "u")
    )
    value = re.sub(r"[^a-z0-9_ ]+", " ", value)
    return " ".join(value.split())


def _resolve_voice_id(request: str, available_voices) -> Optional[str]:
    """Voz que pide la frase: por su identificador (``ef_dora``) o por su nombre (``dora``)."""
    normalized = _normalize_voice_text(request)
    if not normalized:
        return None
    by_id = {_normalize_voice_text(voice): voice for voice in available_voices}
    for identifier, voice in by_id.items():
        if identifier in normalized:
            return voice
    words = set(normalized.split())
    named = [identifier for identifier in by_id if identifier.partition("_")[2] in words]
    if not named:
        return None
    # El mismo nombre existe en varios idiomas ("alex"): primero la voz espanola (e*).
    return by_id[min(named, key=lambda identifier: (not identifier.startswith("e"), identifier))]


def _cambiar_voz(frase: str, mouth) -> Optional[str]:
    """Atiende "cambia la voz a X". Devuelve lo que hay que decir, o None si no es esa orden."""
    normalized = _normalize_voice_text(frase)
    if mouth is None or not any(trigger in normalized for trigger in _FRASES_DE_CAMBIO_DE_VOZ):
        return None
    try:
        available_voices = mouth.get_available_voices()
        if not available_voices:
            return "No encuentro voces disponibles."
        voice_id = _resolve_voice_id(normalized, available_voices)
        if voice_id is None:
            logger.info("Voces disponibles: %s", ", ".join(available_voices))
            return "No he encontrado esa voz."
        if mouth.set_voice(voice_id):
            return f"Voz cambiada a {voice_id}."
        return f"No he podido cambiar a {voice_id}."
    except Exception as e:
        logger.error(f"Error cambiando voz: {e}")
        return "No he podido cambiar la voz."


# ============================================================================
# SESION: DE DONDE LLEGAN LAS ORDENES Y COMO SE RESPONDE
# ============================================================================


@dataclass
class _Sesion:
    """Componentes de JARVIS en marcha y la funcion que entrega la siguiente orden."""

    brain: Any
    executor: Any
    memory: Any
    escuchar: Callable[[], Optional[str]]
    mouth: Any = None
    ear: Any = None

    def hablar(self, texto: str) -> None:
        """Dice ``texto`` y lo deja en la consola (sin voz, es la unica respuesta)."""
        logger.info(f"JARVIS: {texto}")
        if self.mouth is not None:
            try:
                self.mouth.speak(texto)
            except Exception as e:
                logger.error(f"Error al hablar: {e}")

    def preguntar(self, pregunta: str) -> bool:
        """Hace una pregunta de si o no y espera la respuesta. Por palabras completas: "sigue" no es un "si"."""
        self.hablar(pregunta)
        return is_affirmative(self.escuchar())


def _leer_orden_de_teclado() -> Optional[str]:
    """Una orden escrita; None si la linea esta vacia. El fin de la entrada apaga JARVIS como Ctrl+C."""
    try:
        return input("> ").strip() or None
    except EOFError:
        raise KeyboardInterrupt from None


def _esperar_sin_audio(ear, pausa: float = 5.0) -> None:
    """Sin microfono disponible ``listen()`` vuelve al instante: se avisa y se
    espera antes de reintentar, para no girar en vacio llenando el log."""
    estado = getattr(ear, "last_audio_status", None) or {}
    if estado.get("available", True):
        return
    logger.warning(
        "Microfono no disponible (%s): %s Tambien puedes arrancar con python main.py --texto.",
        estado.get("status"),
        estado.get("instructions") or estado.get("detail"),
    )
    time.sleep(pausa)


# ============================================================================
# UNA ORDEN
# ============================================================================


def _es_nombre_de_comando(comando: str) -> bool:
    """Solo un comando sin argumentos sirve como alias de una frase."""
    return (comando or "").isidentifier()


def _ejecutar_comando(executor, respuesta: str) -> Tuple[str, bool]:
    """Ejecuta el comando de ``respuesta``: lo que hay que decir y si se ejecuto bien.

    El exito sale del resultado del ejecutor (``last_outcome``) y no de buscar
    "Error" en el texto: una accion puede acabar bien sin decir nada, y una
    pregunta de confirmacion no es un comando ejecutado.
    """
    try:
        texto = executor.process_and_execute(respuesta)
    except Exception as e:
        logger.error(f"Error ejecutando {respuesta}: {e}")
        return f"Error en ejecuci\u00f3n: {e}", False
    resultado = getattr(executor, "last_outcome", None)
    exito = bool(resultado and resultado.get("success"))
    return texto or ("" if exito else "Error en ejecuci\u00f3n del comando."), exito


def _alias_ejecutable(sesion: _Sesion, frase: str) -> Optional[str]:
    """Comando registrado al que apunta la frase como alias; None si no hay ninguno que se pueda ejecutar."""
    comando = sesion.memory.get_alias(frase)
    if comando and not sesion.executor.get_command_info(comando):
        # El alias apunta a una accion que no esta registrada: la frase sigue el camino normal.
        logger.warning("Alias ignorado: la accion '%s' no esta registrada", comando)
        return None
    return comando or None


def _sugerencia_aceptada(sesion: _Sesion, frase: str) -> Optional[str]:
    """Accion que se parece a la frase, si el usuario confirma que es la que quiere."""
    predictivo = get_predictive_config()
    if not predictivo.enabled:
        return None
    sugerencias = sesion.executor.get_command_suggestions(frase)
    if not sugerencias or sugerencias[0]["score"] < predictivo.prediction_threshold:
        return None
    comando = sugerencias[0]["command"]
    logger.info(f"Sugerencia: {comando} ({sugerencias[0]['score']})")
    aceptada = sesion.preguntar(f"\u00bfQuieres ejecutar {comando.replace('_', ' ')}?")
    return comando if aceptada else None


def _responder_con_el_cerebro(sesion: _Sesion, escuchado: str, respondiendo: bool) -> str:
    """Lo que hay que decir a una frase que decide el cerebro; ejecuta el comando que devuelva."""
    try:
        respuesta = sesion.brain.think(escuchado, use_legacy_execution=False)
    except Exception as e:
        logger.error(f"Error procesando con Brain: {e}")
        return f"Error procesando la petici\u00f3n: {e}"
    if "[CMD:" not in (respuesta or ""):
        return respuesta or ""
    texto, exito = _ejecutar_comando(sesion.executor, respuesta)
    comando = respuesta.replace("[CMD: ", "").replace("]", "").strip()
    # Ni la respuesta a una pregunta, ni una orden que acaba en pregunta, ni un
    # comando con argumentos son un alias.
    if exito and not respondiendo and not get_clarification_channel().has_pending and _es_nombre_de_comando(comando):
        sesion.memory.save_alias(escuchado, comando)
    return texto


def _responder(sesion: _Sesion, escuchado: str) -> str:
    """Atiende una frase por una sola via y devuelve lo que hay que decir ("" si nada)."""
    canal = get_clarification_channel()
    # "No, mejor abre Chrome" en vez de contestar: es una orden como cualquier otra.
    escuchado = canal.take_new_order(escuchado) or escuchado
    frase = escuchado.strip()
    # Con una pregunta pendiente la frase es su respuesta: va directa al cerebro.
    respondiendo = canal.has_pending
    # La orden de mejora va primero: su explicacion puede hablar de cambiar la voz.
    dicho = None if respondiendo else handle_voice_order(frase, sesion.preguntar)
    if dicho is None:
        dicho = _cambiar_voz(frase, sesion.mouth)
    if dicho is not None:
        return dicho
    if not respondiendo:
        alias = _alias_ejecutable(sesion, frase)
        if alias:
            logger.info(f"Comando reconocido directamente: {alias}")
            return _ejecutar_comando(sesion.executor, f"[CMD: {alias}]")[0]
        sugerencia = _sugerencia_aceptada(sesion, frase)
        if sugerencia:
            texto, exito = _ejecutar_comando(sesion.executor, f"[CMD: {sugerencia}]")
            if exito:
                sesion.memory.save_alias(escuchado, sugerencia)
            return texto
    return _responder_con_el_cerebro(sesion, escuchado, respondiendo)


def _bucle(sesion: _Sesion) -> None:
    """Escucha, atiende y responde hasta que se apaga."""
    while True:
        escuchado = sesion.escuchar()
        if not escuchado:
            _esperar_sin_audio(sesion.ear)
            continue
        logger.info(f"TU DIJISTE: '{without_dictation(escuchado)}'")
        try:
            texto = _responder(sesion, escuchado)
        except Exception as e:
            # Una orden que falla se dice; no apaga JARVIS.
            logger.exception("Error atendiendo la orden")
            texto = f"Error atendiendo la orden: {e}"
        save_learned()
        if not texto:
            logger.info("Jarvis ejecuto la accion en silencio.")
            continue
        sesion.hablar(texto)
        # Si era una pregunta, el plazo para contestarla empieza cuando se ha terminado de decir.
        get_clarification_channel().restart_clock()
        sesion.memory.save_conversation(escuchado, texto, None, None, None)


# ============================================================================
# ARRANQUE
# ============================================================================


def _aplicaciones_calibradas() -> int:
    """Cuantas aplicaciones tienen un perfil de calibracion validado en este equipo."""
    try:
        from src.hands.calibration.calibration_profile_storage import get_calibration_profile_store

        return len(get_calibration_profile_store().calibrated_app_ids())
    except Exception as exc:
        logger.warning("No se pudo leer el almacen de calibracion: %s", exc)
        return 0


def _calibraciones_heredadas_dudosas() -> int:
    """Entradas de ``macros_coords.json`` que no encajan con este equipo (solo informativo)."""
    try:
        from src.hands.calibration.coordinate_manager import get_coordinate_manager

        return len(get_coordinate_manager().audit_legacy_calibrations())
    except Exception as exc:
        logger.warning("No se pudieron revisar las calibraciones heredadas: %s", exc)
        return 0


def _preparar_ollama():
    """Asegura que Ollama responde antes de crear Brain y Vision.

    Si no responde, arranca `ollama serve`; ese servidor se cierra al salir
    de JARVIS (o lo cierra su vigilante si JARVIS muere de golpe). Un servidor
    que ya estaba en marcha se reutiliza y no se cierra.
    """
    try:
        servidor = ensure_ollama_server()
    except OllamaServerError as e:
        logger.warning(
            "Ollama no disponible: %s. Brain y Vision fallaran hasta que se arranque.", e
        )
        return None
    if servidor.started_by_us:
        logger.info(
            "Ollama arrancado por JARVIS en %s (PID %s); se cerrara al salir.",
            servidor.host,
            servidor.pid,
        )
    else:
        logger.info("Ollama ya estaba en marcha en %s.", servidor.host)
    return servidor


def _almacen_de_inventario():
    """Base del inventario de este equipo, siempre en ``data/`` del proyecto."""
    from src.hands.inventory.system_inventory_storage import SystemInventoryStorage

    return SystemInventoryStorage(get_project_root() / "data" / "system_inventory.sqlite3")


def _avisador_de_progreso(clock: Callable[[], float] = time.monotonic) -> Callable[[Any], None]:
    """Funcion que anota como va el primer inventario, como mucho cada ``_SEGUNDOS_ENTRE_AVISOS``."""
    siguiente = float("-inf")

    def avisar(progreso: Any) -> None:
        nonlocal siguiente
        if clock() < siguiente:
            return
        siguiente = clock() + _SEGUNDOS_ENTRE_AVISOS
        inventario_logger.info(
            "Progreso inventario: %.1f%% (%d entradas, %d/%d volumenes)",
            progreso.cobertura_global,
            progreso.entradas_procesadas,
            progreso.volumenes_completados,
            progreso.total_volumenes,
        )

    return avisar


def _programar_primer_inventario():
    """Primer inventario del sistema de archivos (3.8.5.1.4.8.1), en segundo plano.

    Se decide si es necesario, se informa de su alcance y se ejecuta sin
    bloquear el arranque ni la conversacion. Devuelve la ejecucion en marcha,
    o None si no hacia falta o no se pudo programar.
    """
    try:
        from src.hands.inventory.system_inventory import (
            GestorPrimerInventario,
            default_contract,
            generate_machine_id,
        )

        almacen = _almacen_de_inventario()
        almacen.initialize()
        gestor = GestorPrimerInventario(
            machine_id=generate_machine_id(), storage=almacen, contrato=default_contract()
        )
        hace_falta, motivo = gestor.debe_ejecutar_primer_inventario()
        if not hace_falta:
            logger.info("Inventario del sistema de archivos no requerido: %s", motivo)
            return None
        alcance = gestor.reportar_alcance()
        logger.info(
            "Primer inventario del sistema de archivos: %s. Alcance: %d volumen(es) a escanear (%s).",
            motivo, alcance.total_volumenes, alcance.sistema_operativo,
        )
        ejecucion = gestor.ejecutar_primera_vez(callback_progreso=_avisador_de_progreso())
        logger.info("Primer inventario iniciado en segundo plano (no bloqueante).")
        return ejecucion
    except Exception as e:
        logger.warning("No se pudo programar el primer inventario del sistema de archivos: %s", e)
        return None


def _programar_registro_de_candidatos(ejecucion_inventario) -> None:
    """Registro de candidatos de aplicacion desde el inventario ya escaneado.

    Hilo en segundo plano que, si se lanzo el primer inventario, espera a que
    termine; solo procesa los volumenes cuyo ultimo escaneo completo aun no
    tiene candidatos.
    """
    try:
        from src.hands.apps.application_discovery import ApplicationDiscovery
        from src.hands.apps.applications_core import get_application_manager
        from src.hands.calibration.calibration_manager import get_calibration_manager
        from src.hands.inventory.system_inventory import generate_machine_id

        almacen = _almacen_de_inventario()
        almacen.initialize()  # con --sin-inventario puede no existir todavia
        ApplicationDiscovery(
            storage=almacen,
            calibration=get_calibration_manager(),
            machine_id=generate_machine_id(),
            app_manager=get_application_manager(),
        ).programar_registro_candidatos_inventario(esperar_a=ejecucion_inventario)
    except Exception as e:
        logger.warning("No se pudo programar el registro de candidatos desde el inventario: %s", e)


def _crear_boca() -> Tuple[Any, str]:
    """La voz de JARVIS, o None y el motivo por el que responde solo por escrito."""
    if Mouth is None:
        return None, MOUTH_IMPORT_ERROR
    try:
        boca = Mouth()
        if boca.tts_engine is None:
            return None, "ningun motor de voz se pudo cargar"
        por_defecto = get_voice_config().default_voice_id
        if not boca.has_voice(boca.get_current_voice()):
            logger.warning(f"La voz configurada '{boca.get_current_voice()}' no existe en {boca.STYLE_VECTOR_FILE}")
            if boca.has_voice(por_defecto):
                boca.set_voice(por_defecto)
        logger.info(f"Voz actual: {boca.get_current_voice()} ({len(boca.get_available_voices())} disponibles)")
        return boca, ""
    except Exception as e:
        logger.error(f"No se pudo inicializar el sistema de voz: {e}")
        return None, str(e)


def _informar_del_estado(memory: Any) -> None:
    logger.info(f"Sistema de calibracion: {_aplicaciones_calibradas()} aplicaciones calibradas en este equipo")
    dudosas = _calibraciones_heredadas_dudosas()
    if dudosas:
        logger.warning(
            f"macros_coords.json: {dudosas} entradas heredadas no encajan con este equipo "
            "(no se usan para decidir si una aplicacion esta calibrada)"
        )
    logger.info(f"Aliases cargados: {len(memory.command_aliases)} estaticos y {len(memory.learned_aliases)} aprendidos")


def _arrancar(args: argparse.Namespace) -> _Sesion:
    """Crea los componentes, dice que falta en este equipo y devuelve la sesion lista."""
    logger.info("[*] Inicializando componentes...")
    _preparar_ollama()
    ear = None if args.texto else Ear()
    brain = Brain(model="llama3")
    executor = get_executor()
    # Antes de despachar cada accion se comprueba que el sistema deja controlar
    # teclado y raton y que no se actua sobre herramientas administrativas; si
    # no, la accion no se ejecuta y se dice el motivo.
    executor.registry.set_preflight_gate(preflight_action)
    # Cada accion que se ejecuta, venga de donde venga, cuenta una vez para lo aprendido.
    executor.registry.set_outcome_observer(record_action_outcome)
    # Un objetivo ("abre X", "pon el canal de Y") se planifica, se ejecuta y se
    # comprueba aqui; el cerebro devuelve entonces lo que hay que decir.
    brain.goal_runner = executor.execute_goal
    memory = Memory()

    if args.sin_inventario:
        logger.info("Primer inventario del disco omitido (--sin-inventario)")
        ejecucion_inventario = None
    else:
        ejecucion_inventario = _programar_primer_inventario()
    _programar_registro_de_candidatos(ejecucion_inventario)

    mouth, motivo_sin_voz = _crear_boca()
    faltan = log_startup_findings(collect_startup_findings(ear=ear, mouth=mouth, mouth_error=motivo_sin_voz), logger)
    if faltan:
        logger.warning("JARVIS arranca en modo degradado: %d componentes no disponibles", faltan)
    _informar_del_estado(memory)
    if start_usage_observer():
        logger.info("Perfil de uso activado: se mide el tiempo de cada aplicacion conocida en primer plano")
    return _Sesion(
        brain=brain, executor=executor, memory=memory, mouth=mouth, ear=ear,
        escuchar=_leer_orden_de_teclado if ear is None else ear.listen,
    )


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="JARVIS: asistente de voz y de escritorio")
    parser.add_argument("--texto", action="store_true", help="escribir las ordenes en vez de decirlas (sin microfono)")
    parser.add_argument("--sin-inventario", action="store_true", help="no lanzar el primer escaneo del disco")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    args = _parse_args(argv)
    # Varios almacenes usan rutas relativas: desde otra carpeta se crearia alli un segundo data/.
    os.chdir(get_project_root())
    setup_logging()
    logger.info("=" * 40)
    logger.info("   SISTEMA JARVIS - INTEGRACION TOTAL   ")
    logger.info("=" * 40)
    try:
        sesion = _arrancar(args)
        logger.info("Sistema Jarvis listo. %s", "Escribe tus ordenes." if args.texto else "Te escucho.")
        _bucle(sesion)
    except KeyboardInterrupt:
        logger.info("Apagando sistemas de Jarvis... Adios.")
    except Exception as e:
        logger.exception("[FALLO CRITICO] %s", e)
        sys.exit(1)
    finally:
        # Lo medido desde la ultima orden.
        save_learned()


if __name__ == "__main__":
    main()
