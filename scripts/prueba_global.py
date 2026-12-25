# -*- coding: ascii -*-
"""
Prueba global de JARVIS: se lanza una vez, dice en pantalla que hacer en cada paso y
deja un resultado que se puede subir a GitHub.

Se abre con doble clic en ``prueba_global.bat`` (Windows) o ``prueba_global.command``
(macOS). Primero van los pasos que necesitan a una persona (unos 15 minutos) y despues
los que se hacen solos. Ningun fallo la para: se anota y se sigue. Si se cierra a
medias, al volver a abrirla sigue por donde iba.

El resultado queda en ``resultado_prueba_global/``: ``resultado_windows_01.txt`` o
``resultado_macos_01.txt`` (resumen, fallos y salidas) y, si no cabe en ``LIMITE_PARTE``,
``..._02.txt``, ``..._03.txt``... El de cada sistema no toca el del otro.
Lo que lleva quitado esta en ``redactar``; ``--tapar CARPETA`` se lo quita a los ``.txt``
de otra carpeta (lo usa ``cerrar_unidad.bat`` con ``salidas_windows``).

Solo usa la biblioteca estandar: tiene que poder arrancar aunque falte todo lo demas.
"""

from __future__ import annotations

import ctypes
import importlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
import urllib.request
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

RAIZ = Path(__file__).resolve().parents[1]
CARPETA = RAIZ / "resultado_prueba_global"
TRABAJO = CARPETA / "_trabajo"
# GitHub admite 100 MB por fichero con git y 25 MB desde la web: con esto valen las dos vias.
LIMITE_PARTE = 20 * 1024 * 1024
ES_WINDOWS, ES_MAC = sys.platform == "win32", sys.platform == "darwin"
SISTEMA = {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)
# Los ficheros de resultado de este sistema.
RESULTADOS = "resultado_%s_*.txt" % SISTEMA

OK, FALLO, SALTADO, BLOQUEADO = "OK", "FALLO", "SALTADO", "BLOQUEADO"
# CREATE_NO_WINDOW: una consola nueva quitaria el primer plano a las ventanas de prueba.
SIN_CONSOLA = 0x08000000 if ES_WINDOWS else 0
MINUTO = 60.0
LIMITE_GRUPO, LIMITE_VENTANAS, LIMITE_FICHERO = 60 * MINUTO, 45 * MINUTO, 10 * MINUTO
# Por muchas pruebas que se cuelguen, un paso acaba: lo que quede sin pasar se dice.
LIMITE_PASO = 240 * MINUTO
# Un fichero que no se puede ni cargar cuenta como fallo y no deja sin pasar los demas de su carpeta.
PYTEST = ("-m", "pytest", "-v", "-rfEs", "-p", "no:cacheprovider", "--continue-on-collection-errors",
          "-o", "faulthandler_timeout=600")
# Las que piden permiso para tocar el equipo de verdad.
DE_VERDAD = {"JARVIS_TEST_GUI_REAL": "1", "JARVIS_TEST_DESPLIEGUE_REAL": "1"}
# Recorre el disco entero: solo se lanza a mano.
NUNCA = {"test_escaneo_volumenes_locales_completo_entorno_real.py"}
PERSONALES = (
    "data/memory/entities.json", "data/memory/conversational_memory.json", "data/memory/world_state.json", "data/launch_evidence.json",
    "data/system_inventory_manifest.json", "tests/hands/calibration/informe_matriz_controlada_calibracion.json",
    "tests/hands/calibration/informe_ui_calibracion_accuracy.json",
)
VOZ_ELEGIDA = RAIZ / "data" / "voice_preference.json"
MODELOS = ("llama3:latest", "qwen3-vl:8b", "qwen3-vl:8b-instruct")
NADIE = "(no hay nadie al teclado)"

Veredicto = Tuple[str, str]


# ============================================================================
# PANTALLA Y PREGUNTAS
# ============================================================================


def decir(texto: str = "") -> None:
    print(texto, flush=True)


def titulo(texto: str) -> None:
    decir("\n" + "=" * 78 + "\n " + texto + "\n" + "=" * 78)


def _olvidar_lo_tecleado() -> None:
    """Un Enter impaciente durante una espera contestaria a la pregunta siguiente sin que nadie la lea."""
    try:
        if not sys.stdin.isatty():
            return
        if ES_WINDOWS:
            consola = importlib.import_module("msvcrt")
            while consola.kbhit():
                consola.getwch()
        else:
            terminal = importlib.import_module("termios")
            terminal.tcflush(sys.stdin, terminal.TCIFLUSH)
    except Exception as exc:  # termios.error no hereda de OSError
        decir("   (No he podido vaciar el teclado: %s)" % exc)


def preguntar(texto: str) -> str:
    """Lo que escribe la persona; ``NADIE`` si no hay teclado."""
    _olvidar_lo_tecleado()
    try:
        return input(texto).strip()
    except EOFError:
        return NADIE


def es_si(respuesta: str) -> bool:
    """Enter, "si", "vale", "ok"..., con tilde, en mayusculas o con punto."""
    letras = "".join(c for c in unicodedata.normalize("NFD", respuesta.lower()) if c.isalpha())
    return letras in ("", "s", "si", "vale", "ok", "bien", "correcto", "claro", "y", "yes")


def confirma(texto: str, por_defecto: bool = True) -> bool:
    respuesta = preguntar("%s [%s] " % (texto, "S/n" if por_defecto else "s/N"))
    if not respuesta:
        return por_defecto
    # "Si, subelo" es un si; "sin subir", "ya lo hare yo" o un punto suelto, no.
    palabra = respuesta.split()[0]
    return palabra[0].isalpha() and es_si(palabra)


# ============================================================================
# ESTADO: LO HECHO SE GUARDA DESPUES DE CADA PASO
# ============================================================================


@dataclass
class Prueba:
    """Una pasada de la prueba: que pasos se han hecho, que se ha contestado y donde estan las salidas."""

    empezada: str = ""
    pasos: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    respuestas: List[str] = field(default_factory=list)
    aplicaciones: str = ""
    # Grupos de pruebas ya pasados (bien, mal, saltadas): al continuar no se repiten.
    grupos: Dict[str, List[int]] = field(default_factory=dict)
    trabajo: Path = TRABAJO

    @property
    def fichero(self) -> Path:
        return self.trabajo / "estado.json"

    def guardar(self) -> None:
        self.trabajo.mkdir(parents=True, exist_ok=True)
        datos = {"empezada": self.empezada, "pasos": self.pasos, "respuestas": self.respuestas,
                 "aplicaciones": self.aplicaciones, "grupos": self.grupos}
        temporal = self.fichero.with_suffix(".tmp")
        temporal.write_text(json.dumps(datos, indent=1), encoding="utf-8")
        for _ in range(10):
            try:
                os.replace(temporal, self.fichero)
                return
            except PermissionError:  # en Windows, un antivirus que lo esta mirando
                time.sleep(0.3)
        # Solo sirve para continuar si se cierra: no es motivo para parar la prueba.
        decir("   (No he podido apuntar por donde voy: si se cierra la ventana, este paso se repetira.)")

    @classmethod
    def recuperar(cls, trabajo: Path = TRABAJO) -> Optional["Prueba"]:
        """La prueba que se quedo a medias en esta carpeta, si la hay y se puede leer."""
        try:
            datos = json.loads((trabajo / "estado.json").read_text(encoding="utf-8"))
            return cls(str(datos["empezada"]), dict(datos["pasos"]), list(datos["respuestas"]),
                       str(datos["aplicaciones"]), dict(datos["grupos"]), trabajo)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def anotar(self, texto: str) -> None:
        """Algo que ha contestado la persona o que conviene leer en el resumen."""
        self.respuestas.append(texto)
        self.guardar()


# ============================================================================
# LANZAR PROGRAMAS: SALIDA A UN FICHERO, CON LIMITE Y SIN COLGARSE
# ============================================================================


def _entorno(**extra: str) -> Dict[str, str]:
    """El de este equipo, sin las variables de prueba que pudiera haber: las pone cada paso.

    Sin PYTHONUTF8: JARVIS no se usa asi, y con ese modo Python no sabe leer lo que
    contesta un Windows en espanol ("Nombre de sesion") y da por cerrado lo que esta abierto.
    """
    limpio = {nombre: valor for nombre, valor in os.environ.items() if not nombre.startswith("JARVIS_")}
    return {**limpio, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(RAIZ), **extra}


# Lo lanzado aqui que puede seguir en marcha: si se cierra esta ventana, se cierra con ella.
_EN_MARCHA: List[subprocess.Popen] = []
_GRUPO_DE_WINDOWS: List[int] = []


class _LimitesBasicos(ctypes.Structure):
    """JOBOBJECT_BASIC_LIMIT_INFORMATION."""

    _fields_ = [("tiempo_proceso", ctypes.c_int64), ("tiempo_total", ctypes.c_int64), ("LimitFlags", ctypes.c_uint32),
                ("minimo", ctypes.c_size_t), ("maximo", ctypes.c_size_t), ("activos", ctypes.c_uint32),
                ("afinidad", ctypes.c_size_t), ("prioridad", ctypes.c_uint32), ("reparto", ctypes.c_uint32)]


class _Limites(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION."""

    _fields_ = [("basicos", _LimitesBasicos), ("contadores", ctypes.c_uint64 * 6), ("memoria", ctypes.c_size_t * 4)]


def _atar_en_windows(proceso: subprocess.Popen) -> None:
    """Windows cierra ese programa cuando acabe este, pero no lo que el haya abierto: puede ser tu navegador."""
    try:
        nucleo = getattr(ctypes, "WinDLL")("kernel32")
        nucleo.CreateJobObjectW.restype = ctypes.c_void_p
        nucleo.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        nucleo.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        if not _GRUPO_DE_WINDOWS:
            limites = _Limites()
            limites.basicos.LimitFlags = 0x2000 | 0x1000  # KILL_ON_JOB_CLOSE | SILENT_BREAKAWAY_OK
            grupo = nucleo.CreateJobObjectW(None, None)
            nucleo.SetInformationJobObject(grupo, 9, ctypes.byref(limites), ctypes.sizeof(limites))
            _GRUPO_DE_WINDOWS.append(grupo)
        nucleo.AssignProcessToJobObject(_GRUPO_DE_WINDOWS[0], int(getattr(proceso, "_handle")))
    except (OSError, AttributeError, TypeError) as exc:
        decir("   (Si cierras esta ventana, cierra tambien los Python que queden abiertos: %s)" % exc)


def _lanzar(orden: Sequence[str], **opciones: Any) -> subprocess.Popen:
    """``Popen`` desde la raiz del proyecto, sin que quede nada suelto si se cierra esta ventana."""
    proceso = subprocess.Popen(list(orden), cwd=str(RAIZ), start_new_session=not ES_WINDOWS, **opciones)
    _EN_MARCHA[:] = [otro for otro in _EN_MARCHA if otro.poll() is None] + [proceso]
    if ES_WINDOWS:
        _atar_en_windows(proceso)
    return proceso


def _al_cerrar_la_ventana(*_senal: Any) -> None:
    """En macOS, cerrar Terminal avisa a este programa y no a los que ha lanzado."""
    for proceso in _EN_MARCHA:
        if proceso.poll() is None:
            _cortar(proceso)
    sys.exit(1)


def _cortar(proceso: subprocess.Popen) -> None:
    """Cierra el proceso lanzado aqui y los que haya abierto el; ningun otro."""
    try:
        if ES_WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proceso.pid)], capture_output=True, timeout=30)
        else:
            os.killpg(proceso.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        proceso.kill()


def _espera(proceso: subprocess.Popen, limite: float) -> Optional[int]:
    """Codigo de salida, o None si se ha tenido que cortar. Ensena que sigue vivo."""
    empezo = avisado = time.monotonic()
    try:
        while proceso.poll() is None:
            ahora = time.monotonic()
            if ahora - empezo > limite:
                _cortar(proceso)
                try:
                    proceso.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    decir("      no se deja cerrar: sigo con lo siguiente")
                return None
            if ahora - avisado >= 15:
                avisado = ahora
                decir("      ... sigue en marcha (%d min %02d s)" % divmod(int(ahora - empezo), 60))
            time.sleep(0.5)
    except KeyboardInterrupt:
        _cortar(proceso)
        raise
    return proceso.returncode


def ejecutar(prueba: Prueba, nombre: str, orden: Sequence[str], limite: float = 10 * MINUTO, **entorno: str) -> Optional[int]:
    """Lanza ``orden`` desde la raiz y guarda toda su salida en ``_trabajo/<nombre>.log``."""
    prueba.trabajo.mkdir(parents=True, exist_ok=True)
    empezo = time.monotonic()
    with open(prueba.trabajo / (nombre + ".log"), "w", encoding="utf-8", errors="replace") as salida:
        salida.write("$ %s\n" % " ".join(orden))
        salida.flush()
        try:
            proceso = _lanzar(orden, stdin=subprocess.DEVNULL, stdout=salida, stderr=subprocess.STDOUT,
                              env=_entorno(**entorno), creationflags=SIN_CONSOLA)
        except OSError as exc:
            salida.write("No se pudo lanzar: %s\n" % exc)
            return 127
        codigo = _espera(proceso, limite)
    with open(prueba.trabajo / (nombre + ".log"), "a", encoding="utf-8") as salida:
        salida.write("\n[%s en %.0f s]\n" % ("codigo %d" % codigo if codigo is not None else "CORTADO por tardar demasiado",
                                            time.monotonic() - empezo))
    return codigo


def _interprete() -> str:
    """El Python del entorno virtual del proyecto, que es el que tiene los paquetes; si no lo hay, este."""
    for carpeta in ("venv", ".venv"):
        candidato = RAIZ / carpeta / ("Scripts/python.exe" if ES_WINDOWS else "bin/python")
        if candidato.exists():
            return str(candidato)
    return sys.executable


def python(*argumentos: str) -> List[str]:
    return [_interprete(), *argumentos]


# ============================================================================
# PYTEST
# ============================================================================


def leer_junit(fichero: Path) -> Dict[str, Any]:
    """Cuantas pruebas han pasado, fallado y saltado, y el texto de cada fallo."""
    cuenta: Dict[str, Any] = {"bien": 0, "mal": 0, "saltadas": 0, "fallos": []}
    try:
        # Lo escribe el pytest que se acaba de lanzar aqui: no viene de fuera.
        casos = ElementTree.parse(fichero).iter("testcase")
    except (OSError, ElementTree.ParseError):
        return cuenta
    for caso in casos:
        malo = next((hijo for hijo in caso if hijo.tag in ("failure", "error")), None)
        if malo is not None:
            cuenta["mal"] += 1
            nombre = "%s::%s" % (caso.get("classname", ""), caso.get("name", ""))
            cuenta["fallos"].append("%s\n%s\n%s" % (nombre, malo.get("message") or "", malo.text or ""))
        elif any(hijo.tag == "skipped" for hijo in caso):
            cuenta["saltadas"] += 1
        else:
            cuenta["bien"] += 1
    return cuenta


def pasar_pruebas(prueba: Prueba, nombre: str, rutas: Sequence[str], limite: float, **entorno: str) -> Dict[str, Any]:
    """Pasa pytest a ``rutas`` en un proceso aparte: si se cuelga o se rompe, los demas siguen."""
    junit = prueba.trabajo / (nombre + ".xml")
    junit.unlink(missing_ok=True)
    codigo = ejecutar(prueba, nombre, python(*PYTEST, "--junitxml=%s" % junit, *rutas), limite, **entorno)
    cuenta = leer_junit(junit)
    # 0: todo bien. 1: hay fallos, ya contados. 5: no habia pruebas. Cualquier otra cosa, o que no haya dejado
    # su informe, es que pytest no ha llegado a arrancar o no ha acabado.
    cuenta["entero"] = junit.exists() and (codigo in (0, 5) or (codigo == 1 and cuenta["mal"] > 0))
    if not cuenta["entero"]:
        cuenta["mal"] += 1
        cuenta["fallos"].append("%s: pytest no ha terminado (%s). Mira su salida." % (
            nombre, "cortado" if codigo is None else "codigo %s" % codigo))
    (prueba.trabajo / (nombre + ".fallos")).write_text("\n\n".join(cuenta["fallos"]), encoding="utf-8", errors="replace")
    decir("   %-44s %4d bien  %3d mal  %3d saltadas" % (nombre, cuenta["bien"], cuenta["mal"], cuenta["saltadas"]))
    return cuenta


def _ficheros_de(rutas: Sequence[str]) -> List[str]:
    """Los ficheros de pruebas que hay en esas rutas, sin los que llevan ``--ignore``."""
    fuera = {ruta.partition("=")[2] for ruta in rutas if ruta.startswith("--ignore=")}
    dentro: List[Path] = []
    for ruta in rutas:
        if not ruta.startswith("--"):
            dentro += sorted((RAIZ / ruta).rglob("test_*.py")) or [RAIZ / ruta]
    return [fichero.relative_to(RAIZ).as_posix() for fichero in dentro if str(fichero) not in fuera]


def _pasar_grupo(prueba: Prueba, nombre: str, rutas: Sequence[str], limite: float, fin: float,
                 **entorno: str) -> Dict[str, Any]:
    """Pasa un grupo. Si una carpeta se cuelga o se rompe, la repite fichero a fichero: solo se pierde el culpable."""
    cuenta = pasar_pruebas(prueba, nombre, rutas, limite, **entorno)
    ficheros = _ficheros_de(rutas)
    if cuenta.get("entero", True) or len(ficheros) < 2:
        return cuenta
    decir("   No se ha podido pasar de una vez: la repito fichero a fichero.")
    # Lo de la pasada a medias saldra ahora en su fichero.
    (prueba.trabajo / (nombre + ".fallos")).unlink(missing_ok=True)
    total = {"bien": 0, "mal": 0, "saltadas": 0}
    for numero, ruta in enumerate(ficheros, 1):
        if time.monotonic() > fin:
            total["mal"] += 1
            prueba.anotar("[%s] %s: sin pasar por falta de tiempo desde %s" % (FALLO, nombre, ruta))
            break
        suelto = pasar_pruebas(prueba, "%s_%03d" % (nombre, numero), [ruta], min(limite, LIMITE_FICHERO), **entorno)
        for clave in total:
            total[clave] += suelto[clave]
    return total


def _pasar_grupos(prueba: Prueba, grupos: Sequence[Tuple[str, List[str]]], limite: float, **entorno: str) -> Veredicto:
    fin = time.monotonic() + LIMITE_PASO
    for nombre, rutas in grupos:
        if nombre not in prueba.grupos and time.monotonic() < fin:
            cuenta = _pasar_grupo(prueba, nombre, rutas, limite, fin, **entorno)
            prueba.grupos[nombre] = [cuenta["bien"], cuenta["mal"], cuenta["saltadas"]]
            prueba.guardar()
    hechos = [prueba.grupos[nombre] for nombre, _rutas in grupos if nombre in prueba.grupos]
    bien, mal, saltadas = (sum(cuenta[i] for cuenta in hechos) for i in range(3))
    detalle = "%d bien, %d mal, %d saltadas" % (bien, mal, saltadas)
    if len(hechos) < len(grupos):
        detalle += "; SIN PASAR por falta de tiempo: " + ", ".join(n for n, _rutas in grupos if n not in prueba.grupos)
    return (FALLO if mal or len(hechos) < len(grupos) else OK), detalle


def grupos_sin_ventanas(raiz: Path = RAIZ) -> List[Tuple[str, List[str]]]:
    """Un grupo por carpeta de ``tests``; ``tests/hands``, que es la mayor, por subcarpetas.

    Sin los ficheros que pasan despues enteros, y con todo permitido, en ``grupos_con_ventanas``.
    """
    pruebas = raiz / "tests"
    aparte = {raiz / rutas[0] for _nombre, rutas in grupos_con_ventanas(raiz)}
    carpetas = [c for c in sorted(pruebas.iterdir()) if c.is_dir() and c.name not in ("hands", "__pycache__")]
    manos = pruebas / "hands"
    if manos.is_dir():
        carpetas += [c for c in sorted(manos.iterdir()) if c.is_dir() and c.name != "__pycache__"]
        sueltas = [f for f in sorted(manos.glob("test_*.py")) if f not in aparte]
    else:
        sueltas = []
    grupos = [("10_" + c.relative_to(pruebas).as_posix().replace("/", "_"),
               [c.relative_to(raiz).as_posix(), *("--ignore=%s" % f for f in sorted(aparte) if c in f.parents)])
              for c in carpetas if any(c.rglob("test_*.py"))]
    if sueltas:
        grupos.append(("10_hands_sueltas", [f.relative_to(raiz).as_posix() for f in sueltas]))
    return grupos


def grupos_con_ventanas(raiz: Path = RAIZ) -> List[Tuple[str, List[str]]]:
    """Una pasada por fichero de los que abren programas o tocan el equipo de verdad."""
    grupos = []
    for fichero in sorted((raiz / "tests").rglob("test_*.py")):
        if fichero.name in NUNCA:
            continue
        texto = fichero.read_text(encoding="utf-8", errors="replace")
        if "entorno_real" in fichero.name or any(variable in texto for variable in DE_VERDAD):
            ruta = fichero.relative_to(raiz).as_posix()
            grupos.append(("20_" + ruta[len("tests/"):-len(".py")].replace("/", "_"), [ruta]))
    return grupos


# ============================================================================
# PASOS
# ============================================================================


def _contesta(orden: Sequence[str], limite: float = 30) -> Tuple[Optional[int], str]:
    """(codigo, lo que escribe) de una orden corta; codigo None si no esta instalada o no acaba.

    A un fichero y no a una tuberia: si deja algo en marcha con la tuberia abierta, leerla no acabaria nunca.
    """
    with tempfile.TemporaryFile() as salida:
        try:
            proceso = _lanzar(orden, stdin=subprocess.DEVNULL, stdout=salida, stderr=subprocess.STDOUT,
                              creationflags=SIN_CONSOLA)
        except OSError as exc:
            return None, type(exc).__name__
        try:
            codigo = proceso.wait(timeout=limite)
        except subprocess.TimeoutExpired:
            _cortar(proceso)
            return None, "no contesta en %.0f s" % limite
        salida.seek(0)
        return codigo, salida.read().decode("utf-8", "replace").strip()


def _linea_de(orden: Sequence[str]) -> str:
    """Lo que contesta un programa, o por que no contesta."""
    codigo, texto = _contesta(orden)
    return texto if codigo is not None else "no disponible (%s)" % texto


def _modelos_de_ollama() -> Optional[List[str]]:
    """Los modelos que tiene descargados; None si Ollama no esta en marcha.

    Se pregunta al servicio y no a ``ollama list``, que en Windows arranca la aplicacion y no vuelve.
    """
    try:
        sin_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with sin_proxy.open("http://127.0.0.1:11434/api/tags", timeout=5) as respuesta:
            return [str(modelo["name"]) for modelo in json.load(respuesta)["models"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def paso_equipo(prueba: Prueba) -> Veredicto:
    libre = shutil.disk_usage(RAIZ).free / 1e9
    datos = [
        "Sistema: %s" % platform.platform(), "Procesador: %s, %s nucleos" % (platform.machine(), os.cpu_count()),
        "Python: %s" % sys.version.split()[0], "En entorno virtual: %s" % (sys.prefix != sys.base_prefix),
        "Disco libre: %.0f GB" % libre, "Version de JARVIS: %s" % _linea_de(["git", "log", "-1", "--format=%h %ad", "--date=short"]),
        # Los que no estan en git, no: su nombre puede ser personal y esto se publica.
        "Ficheros cambiados sin guardar en git:\n%s" % _linea_de(["git", "status", "--short", "--untracked-files=no"]),
        "Modelos de Ollama: %s" % ", ".join(_modelos_de_ollama() or ["ninguno, o Ollama no esta abierto"]),
        "Tarjeta grafica: %s" % _linea_de(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"]),
    ]
    (prueba.trabajo / "00_equipo.log").write_text("\n".join(datos) + "\n", encoding="utf-8")
    decir("   " + "\n   ".join(datos[:6]))
    return OK, datos[0]


_COMPROBAR_DEPENDENCIAS = (
    "import importlib.util as u, sys; p='docs/requirements/install_jarvis.py';"
    "s=u.spec_from_file_location('i', p); m=u.module_from_spec(s); s.loader.exec_module(m);"
    "m.verificar_imports(); m.comprobar_modelo_de_voz();"
    "print('\\n'.join(['ERROR: '+x for x in m.problemas]+['AVISO: '+x for x in m.avisos])); sys.exit(2 if m.problemas else 1 if m.avisos else 0)"
)


def _faltan_modelos() -> List[str]:
    instalados = _modelos_de_ollama()
    if instalados is None:
        preguntar("\n   Ollama no esta abierto. Abrelo, espera unos segundos y pulsa Enter\n"
                  "   (si no lo tienes instalado, pulsa Enter sin mas): ")
        instalados = _modelos_de_ollama()
    if instalados is None:
        return ["AVISO: Ollama no contesta: sin el, JARVIS solo entiende las ordenes directas"]
    # Por nombre completo: "qwen3-vl:8b" tambien es el principio de "qwen3-vl:8b-instruct".
    return ["AVISO: falta el modelo %s de Ollama" % modelo for modelo in MODELOS if modelo not in instalados]


def _lo_que_falta(prueba: Prueba, nombre: str) -> List[str]:
    """Paquetes que no se importan y modelos que no estan. Vacio si no falta nada."""
    codigo = ejecutar(prueba, nombre, python("-c", _COMPROBAR_DEPENDENCIAS), 15 * MINUTO)
    salida = (prueba.trabajo / (nombre + ".log")).read_text(encoding="utf-8", errors="replace")
    faltan = [linea for linea in salida.splitlines() if linea.startswith(("ERROR:", "AVISO:"))]
    if codigo != 0 and not faltan:
        faltan = ["ERROR: no se han podido comprobar los paquetes (codigo %s)" % codigo]
    return faltan + _faltan_modelos()


def paso_dependencias(prueba: Prueba) -> Veredicto:
    decir("   Compruebo los paquetes de Python uno a uno...")
    faltan = _lo_que_falta(prueba, "01_dependencias")
    if not faltan:
        return OK, "no falta nada"
    decir("\n   Falta esto:\n   " + "\n   ".join(faltan))
    if not confirma("\n   Lo instalo ahora? Puede descargar varios GB y tardar mas de media hora."):
        return FALLO, "%d cosas sin instalar" % len(faltan)
    decir("   Instalando. Todo queda escrito en el resultado; aqui solo veras que sigue en marcha.")
    instalador = str(RAIZ / "docs" / "requirements" / "install_jarvis.py")
    codigo = ejecutar(prueba, "02_instalacion", python(instalador, "--si"), 180 * MINUTO)
    decir("   Vuelvo a mirar si falta algo...")
    faltan = _lo_que_falta(prueba, "02_tras_instalar")  # el instalador acaba bien aunque falte algo prescindible
    if codigo == 0 and not faltan:
        return OK, "instalado todo lo que faltaba"
    return FALLO, "instalador: codigo %s; sigue faltando: %s" % (codigo, "; ".join(faltan) or "nada")


_VER_PERMISOS = (
    "from src.desktop.platform_contract import get_desktop_platform as g\n"
    "for p in g().check_permissions(): print(p.kind.value, p.status.value, p.instructions)"
)


def paso_permisos(prueba: Prueba) -> Veredicto:
    codigo = ejecutar(prueba, "03_permisos", python("-c", _VER_PERMISOS), 2 * MINUTO)
    lineas = (prueba.trabajo / "03_permisos.log").read_text(encoding="utf-8", errors="replace").splitlines()
    if codigo != 0:
        return FALLO, "no se han podido mirar (codigo %s)" % codigo
    # El de automatizacion macOS no lo dice hasta que se usa, y JARVIS no lo necesita.
    faltan = [linea for linea in lineas
              if ("SIN_PERMISO" in linea or "NO_VERIFICADO" in linea) and not linea.startswith("automation")]
    if not faltan:
        return OK, "todos concedidos"
    decir("   Faltan:\n   " + "\n   ".join(faltan))
    decir("\n   1. Abre Ajustes del Sistema > Privacidad y seguridad.")
    decir("   2. En Accesibilidad, Grabacion de pantalla y Microfono, activa Terminal.")
    decir("   3. macOS solo los aplica al volver a abrir Terminal del todo: la prueba seguira por este mismo paso.")
    if preguntar("\n   Escribe 'listo' cuando los hayas concedido, o pulsa Enter para seguir sin ellos: ").lower() == "listo":
        raise SystemExit("Muy bien: sal de Terminal con Cmd+Q (cerrar la ventana no basta), vuelve a abrir\n"
                         "prueba_global.command y di que si a continuar.")
    return FALLO, "; ".join(faltan)


def _ordenes() -> List[Tuple[str, bool, str]]:
    """Frase, si hay que contestar que si, y lo que deberia pasar."""
    editor = "TextEdit" if ES_MAC else "el bloc de notas"
    return [
        ("que puedes hacer", False, "Dice en voz alta lo que sabe hacer, sin cortarse."),
        ("abre " + editor, False, "Se abre UNA ventana de %s." % editor),
        ("abre " + editor, False, "No abre otra: dice que ya esta abierto."),
        ("cierra " + editor, True, "Pregunta si lo cierra, yo contesto que si, y se cierra."),
        ("abre youtube", False, "Se abre YouTube en tu navegador, en UNA sola pestana."),
        ("abre el zampabollos galactico", False, "Dice que no lo encuentra o pregunta. No abre nada."),
        ("abre la calculadora en la pantalla 2", False,
         "Con dos pantallas, la calculadora sale en la segunda. Con una, dice que no hay pantalla 2."),
        ("cierra la calculadora", True, "Pregunta, contesto que si, y se cierra (si estaba abierta)."),
        ("cuentame un chiste corto", False, "Contesta algo con sentido: esto lo piensa el modelo."),
        ("que hora es", False, "Dice la hora que es de verdad."),
        ("busca gatos en internet", False, "Se abre la busqueda en Google, en UNA sola pestana."),
        ("cambia la voz a dora", False, "La voz cambia a una de mujer en espanol."),
        ("que aplicaciones uso mas", False, "Contesta con una frase sobre tu perfil de uso."),
    ]


def _una_orden(prueba: Prueba, jarvis: Any, frase: str, contestar: bool, esperado: str) -> bool:
    decir("\n   ORDEN:     %s\n   DEBERIA:   %s" % (frase, esperado))
    respuesta = jarvis.ordenar(frase)
    decir("   CONTESTA:  %s" % respuesta)
    pregunta = "?" in respuesta if contestar else respuesta.rstrip().endswith("?")
    if pregunta:
        # Sin contestarla, la orden siguiente se tomaria por su respuesta.
        contestacion = "si" if contestar else "no"
        respuesta += " [%s] -> %s" % (contestacion, jarvis.ordenar(contestacion))
        decir("   LE DIGO QUE %s: %s" % (contestacion.upper(), respuesta.rsplit(" -> ", 1)[1]))
    opinion = preguntar("   Ha pasado eso? Enter = si. Si no, escribe que ha pasado: ")
    bien = es_si(opinion)
    prueba.anotar("[%s] orden '%s' -> '%s'%s" % (OK if bien else FALLO, frase, respuesta, "" if bien else " | " + opinion))
    return bien


def _arrancar_jarvis(prueba: Prueba) -> Any:
    """JARVIS en marcha y manejado por teclado, o None si no arranca."""
    from tests.helpers.despliegue_real import JarvisPorTeclado

    decir("   Arranco JARVIS. La primera vez puede tardar varios minutos...")
    try:
        return JarvisPorTeclado(espera_arranque=10 * MINUTO)
    except (AssertionError, OSError) as exc:
        prueba.anotar("[%s] JARVIS no arranca: %s" % (FALLO, exc))
        return None


def paso_ordenes(prueba: Prueba) -> Veredicto:
    antes = VOZ_ELEGIDA.read_bytes() if VOZ_ELEGIDA.is_file() else None
    try:
        return _dar_ordenes(prueba)
    finally:  # una de las ordenes cambia la voz: se deja la que habia
        if antes is None:
            VOZ_ELEGIDA.unlink(missing_ok=True)
        else:
            VOZ_ELEGIDA.write_bytes(antes)


def _dar_ordenes(prueba: Prueba) -> Veredicto:
    malas, dicho = 0, []
    jarvis = _arrancar_jarvis(prueba)
    for frase, contestar, esperado in _ordenes():
        if jarvis is None:
            malas = len(_ordenes())
            break
        try:
            malas += 0 if _una_orden(prueba, jarvis, frase, contestar, esperado) else 1
        except (AssertionError, OSError) as exc:
            malas += 1
            decir("   No ha contestado: lo anoto, lo vuelvo a arrancar y sigo con la siguiente.")
            prueba.anotar("[%s] orden '%s': %s" % (FALLO, frase, exc))
            dicho += jarvis.salida
            jarvis.liberar()
            jarvis = _arrancar_jarvis(prueba)
        finally:
            (prueba.trabajo / "04_ordenes.log").write_text(
                "\n".join(dicho + (jarvis.salida if jarvis else [])), encoding="utf-8", errors="replace")
    if jarvis is not None:
        jarvis.liberar()
    return (FALLO if malas else OK), "%d de %d ordenes mal" % (malas, len(_ordenes()))


def _escuchar_a_jarvis(proceso: subprocess.Popen, lineas: List[str], acabado: threading.Event) -> None:
    """Guarda lo que dice JARVIS y ensena la conversacion."""
    assert proceso.stdout is not None
    for linea in proceso.stdout:
        lineas.append(linea.rstrip())
        if "TU DIJISTE" in linea or "JARVIS: " in linea or "listo" in linea:
            decir("      " + linea.rstrip())
    if not acabado.is_set():
        decir("      JARVIS se ha cerrado solo. Pulsa Enter para seguir.")


def paso_voz(prueba: Prueba) -> Veredicto:
    decir("   Cuando salga 'Te escucho', di estas frases, esperando a que conteste cada vez:")
    for numero, frase in enumerate(("que puedes hacer", "abre la calculadora", "cierra la calculadora", "si"), 1):
        decir("      %d. \"%s\"" % (numero, frase))
    decir("   Despues quedate callado diez segundos y pulsa Enter.")
    decir("   Lo que JARVIS oiga mientras tanto queda escrito en el resultado.\n")
    lineas: List[str] = []
    acabado = threading.Event()
    proceso = _lanzar(python("-u", "main.py", "--sin-inventario"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=_entorno())
    threading.Thread(target=_escuchar_a_jarvis, args=(proceso, lineas, acabado), daemon=True).start()
    try:
        preguntar("")
    finally:
        acabado.set()
        _cortar(proceso)
        (prueba.trabajo / "05_voz.log").write_text("\n".join(lineas), encoding="utf-8", errors="replace")
    preguntas = (
        ("Ha escrito bien lo que has dicho?", "transcripcion"), ("Has oido su voz?", "voz"),
        ("Se ha abierto y cerrado la calculadora?", "acciones"), ("Se ha quedado quieto mientras callabas?", "silencio"),
    )
    malas = []
    for texto, nombre in preguntas:
        opinion = preguntar("   %s Enter = si. Si no, escribe que ha pasado: " % texto)
        bien = es_si(opinion)
        prueba.anotar("[%s] por voz, %s%s" % (OK if bien else FALLO, nombre, "" if bien else ": " + opinion))
        malas += [] if bien else [nombre]
    return (FALLO if malas else OK), "mal: " + ", ".join(malas) if malas else "bien"


def paso_programas(prueba: Prueba) -> Veredicto:
    decir("   Escribe programas tuyos que quieras que JARVIS sepa abrir, como se los dirias,")
    decir("   separados por punto y coma. Se abren y se cierran solos mas adelante.")
    decir("   Que no tengan nada sin guardar. Ejemplo: paint; spotify; visual studio code")
    dichos = preguntar("   Programas (Enter = solo la calculadora): ")
    prueba.aplicaciones = dichos if dichos not in ("", NADIE) else "calculadora"
    prueba.guardar()
    return OK, prueba.aplicaciones


def paso_sin_ventanas(prueba: Prueba) -> Veredicto:
    if ES_WINDOWS:
        # Aplicaciones del ultimo escaneo, sin repetirlo: las usan las pruebas de la base real.
        codigo = ejecutar(prueba, "09_registrar_candidatos",
                          python("scripts/registrar_candidatos_inventario.py", "--volumen", "C:"), 30 * MINUTO, PROMPT="$P$G")
        if codigo != 0:
            prueba.anotar("[%s] registrar los programas del inventario: codigo %s" % (FALLO, codigo))
    return _pasar_grupos(prueba, grupos_sin_ventanas(), LIMITE_GRUPO)


def paso_con_ventanas(prueba: Prueba) -> Veredicto:
    return _pasar_grupos(prueba, grupos_con_ventanas(), LIMITE_VENTANAS, **DE_VERDAD,
                         JARVIS_APLICACIONES_ACEPTACION=prueba.aplicaciones or "calculadora")


def _ordenes_de_macos() -> Iterator[Tuple[str, List[str]]]:
    """Las comprobaciones de una linea de ``mejora/pendientes_macos.txt``."""
    for numero, linea in enumerate((RAIZ / "mejora" / "pendientes_macos.txt").read_text(encoding="utf-8").splitlines(), 1):
        orden = linea.split(" | ")[-1].strip()
        if orden.startswith("python -c "):
            yield "30_macos_%02d" % numero, python(*shlex.split(orden)[1:])


def paso_medidas(prueba: Prueba) -> Veredicto:
    """Guiones de medida y diagnostico: lo que importa es su salida, que va entera al resultado."""
    ordenes = [
        ("30_inventario_del_proyecto", python("scripts/inventario_proyecto.py")),
        ("30_datos_portables", python("scripts/datos_portables.py")),
        ("30_medir_planificacion", python("scripts/medir_planificacion.py")),
    ]
    if ES_WINDOWS:
        ordenes.append(("30_diagnostico_calibracion", python("scripts/diagnostico_calibracion_windows.py")))
    if ES_MAC:
        ordenes += list(_ordenes_de_macos())
    malas = []
    for nombre, orden in ordenes:
        codigo = ejecutar(prueba, nombre, orden, 15 * MINUTO)
        decir("   %-44s %s" % (nombre, "bien" if codigo == 0 else "codigo %s" % codigo))
        malas += [] if codigo == 0 else [nombre]
    return (FALLO if malas else OK), "mal: " + ", ".join(malas) if malas else "%d medidas" % len(ordenes)


def paso_automejora(prueba: Prueba) -> Veredicto:
    del prueba  # solo mira si esta configurada
    try:
        ajustes = json.loads((RAIZ / "config" / "automejora.json").read_text(encoding="utf-8-sig"))
        configurada = bool(ajustes["proveedor"]["modelo"] and ajustes["asistente"]["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        configurada = False
    if not (os.environ.get("OPENAI_API_KEY") and configurada):
        return BLOQUEADO, "falta la clave de OpenAI o configurar config/automejora.json (ver README, 5.5)"
    return SALTADO, "configurada: pruebala diciendo 'jarvis mejorate' y una mejora pequena"


@dataclass(frozen=True)
class Paso:
    """Un paso: que hace, que tiene que hacer la persona y cuanto tarda."""

    clave: str
    nombre: str
    que_hace: str
    que_haces: str
    tarda: str
    funcion: Callable[[Prueba], Veredicto]
    atendido: bool = True


def pasos() -> List[Paso]:
    nada = "Nada."
    todos = [
        Paso("equipo", "Este ordenador", "Apunta el sistema, la version y los modelos que hay.", nada, "unos segundos", paso_equipo),
        Paso("dependencias", "Lo que JARVIS necesita", "Comprueba los paquetes de Python y los modelos de Ollama.",
             "Si falta algo, decir si lo instalo.", "2 minutos; si hay que instalar, bastante mas", paso_dependencias),
        Paso("ordenes", "Ordenes escritas", "Arranca JARVIS y le escribe trece ordenes, una a una.",
             "Mirar la pantalla y decir si ha pasado lo que pone en DEBERIA. Antes, cierra %s y la calculadora." % (
                 "TextEdit" if ES_MAC else "el Bloc de notas"), "unos 9 minutos", paso_ordenes),
        Paso("voz", "Ordenes habladas", "Arranca JARVIS con el microfono.",
             "Decir cuatro frases y contestar cuatro preguntas. Necesitas microfono y altavoces.", "unos 4 minutos", paso_voz),
        Paso("programas", "Tus programas", "Te pide que programas quieres que pruebe a abrir y cerrar.", "Escribir sus nombres.",
             "un momento", paso_programas),
        Paso("sin_ventanas", "Pruebas que no abren nada", "Pasa todas las pruebas de codigo, carpeta a carpeta.", nada,
             "de 10 a 40 minutos", paso_sin_ventanas, atendido=False),
        Paso("con_ventanas", "Pruebas con ventanas de verdad",
             "Abre, mueve, calibra y cierra ventanas de prueba, el Bloc de notas, la calculadora y tus programas.",
             "NO TOCAR el raton ni el teclado.", "de 30 a 90 minutos", paso_con_ventanas, atendido=False),
        Paso("medidas", "Medidas y diagnostico", "Mide el planificador y mira que hay en la carpeta del proyecto.", nada,
             "unos 5 minutos", paso_medidas, atendido=False),
        Paso("automejora", "Automejora", "Mira si 'jarvis mejorate' esta configurado. No envia nada.", nada, "un momento",
             paso_automejora, atendido=False),
    ]
    if ES_MAC:
        todos.insert(2, Paso("permisos", "Permisos de macOS", "Comprueba que Terminal puede manejar ventanas, ver la pantalla y oir.",
                             "Conceder los que falten, siguiendo lo que salga en pantalla.", "3 minutos", paso_permisos))
    return todos


# ============================================================================
# RESULTADO
# ============================================================================

_RUTA_DE_USUARIO = re.compile(r"(?i)([a-z]:[\\/]{1,2}users[\\/]{1,2}|/users/|/home/)[^\\/\s\"'<>|:]{1,64}")
# El titulo de una ventana dice que correo o que documento hay abierto, y sale al describirla en un fallo.
_TITULO = re.compile(r"""(?i)(tit(?:le|ulo)["']?\s{0,3}[:=]\s{0,3})(["'])(?!JARVIS)(?:\\.|(?!\2)[^\\\n]){1,500}\2""")
_PROGRAMAS = re.compile(r"(?i)(lo que m[a\u00e1]s usas: )[^\n]{1,500}")
_CORREO = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,4}")


def redactar(texto: str) -> str:
    """Quita lo personal: carpeta y nombre del usuario, nombre e identificador del equipo, correos, titulos de
    ventana y que programas usa mas."""
    identificador = RAIZ / "data" / "machine_id"
    propios = {Path.home().name: "<usuario>", platform.node().split(".")[0]: "<equipo>",
               identificador.read_text(encoding="utf-8").strip() if identificador.is_file() else "": "<equipo>"}
    # Antes que las rutas: una carpeta con espacios ("Ana Maria") se quedaria a medias.
    for nombre, marca in propios.items():
        if len(nombre) >= 3:
            texto = re.sub(r"(?i)\b%s\b" % re.escape(nombre), lambda _hallado, puesta=marca: puesta, texto)
    texto = _PROGRAMAS.sub(r"\1<programas>", _TITULO.sub(r"\1\2<titulo>\2", texto))
    return _CORREO.sub("<correo>", _RUTA_DE_USUARIO.sub(lambda hallado: hallado.group(1) + "<usuario>", texto))


def _seccion(nombre: str, texto: str) -> str:
    return "\n\n%s\n## %s\n%s\n%s" % ("#" * 78, nombre, "#" * 78, texto)


def _resumen(prueba: Prueba) -> str:
    lineas = ["RESULTADO DE LA PRUEBA GLOBAL DE JARVIS", "Empezada: %s | Sistema: %s" % (prueba.empezada, sys.platform), ""]
    for paso in pasos():
        hecho = prueba.pasos.get(paso.clave, {"estado": "SIN HACER", "detalle": "", "segundos": 0})
        lineas.append("%-10s %-32s %6.0f s  %s" % (hecho["estado"], paso.nombre, hecho["segundos"], hecho["detalle"]))
    return "\n".join(lineas + ["", "LO QUE HAS CONTESTADO"] + (prueba.respuestas or ["(nada)"]))


def componer(prueba: Prueba) -> Iterator[str]:
    """El resultado entero, por trozos: resumen, fallos juntos y, detras, cada salida completa."""
    yield redactar(_resumen(prueba))
    fallos = [f for f in sorted(prueba.trabajo.glob("*.fallos")) if f.stat().st_size]
    yield _seccion("FALLOS DE LAS PRUEBAS (%d grupos)" % len(fallos), "")
    for fichero in fallos:
        yield redactar("\n--- %s\n%s\n" % (fichero.stem, fichero.read_text(encoding="utf-8", errors="replace")))
    for fichero in sorted(prueba.trabajo.glob("*.log")):
        yield redactar(_seccion("SALIDA DE " + fichero.stem, fichero.read_text(encoding="utf-8", errors="replace")))


class _Partes:
    """Fichero de resultado que, al llenarse, continua en el siguiente."""

    AVISO = 200  # bytes que se guardan para decir donde continua

    def __init__(self, carpeta: Path, limite: int) -> None:
        self.carpeta, self.limite = carpeta, limite
        self.rutas: List[Path] = []
        self._abrir("")

    @staticmethod
    def _nombre(numero: int) -> str:
        return "resultado_%s_%02d.txt" % (SISTEMA, numero)

    def _abrir(self, cabecera: str) -> None:
        self.rutas.append(self.carpeta / self._nombre(len(self.rutas) + 1))
        self._salida = open(self.rutas[-1], "wb")
        self._ocupado = self._salida.write(cabecera.encode("utf-8"))

    def escribir(self, linea: str) -> None:
        datos = linea.encode("utf-8", errors="replace")[: self.limite // 2]
        if self._ocupado + len(datos) > self.limite - self.AVISO:
            anterior = self.rutas[-1].name
            self._salida.write(("\n[CONTINUA EN %s]\n" % self._nombre(len(self.rutas) + 1)).encode("utf-8"))
            self.cerrar()
            self._abrir("[CONTINUACION DE %s]\n" % anterior)
        self._ocupado += self._salida.write(datos)

    def cerrar(self) -> None:
        self._salida.close()


def escribir_partes(trozos: Iterator[str], carpeta: Path = CARPETA, limite: int = LIMITE_PARTE) -> List[Path]:
    """Reparte el texto en ``resultado_<sistema>_01.txt``, ``..._02.txt``... de ``limite`` bytes como mucho."""
    carpeta.mkdir(parents=True, exist_ok=True)
    for vieja in carpeta.glob(RESULTADOS):
        vieja.unlink()
    partes = _Partes(carpeta, limite)
    try:
        for trozo in trozos:
            for linea in trozo.splitlines(keepends=True):
                partes.escribir(linea)
    finally:
        partes.cerrar()
    return partes.rutas


# ============================================================================
# SUBIRLO
# ============================================================================


def _git(*argumentos: str) -> Tuple[Optional[int], str]:
    """Codigo y salida de git; None si no esta o no contesta."""
    return _contesta(["git", *argumentos], 300)


def subir() -> bool:
    """Sube solo el resultado de este sistema, con un commit propio y sin forzar nada. False si no se ha podido."""
    preparados, motivo = _git("diff", "--cached", "--quiet")
    if preparados != 0:
        decir("   Tienes cambios preparados en git y no los quiero mezclar con esto." if preparados == 1
              else "   git no funciona en esta carpeta: %s" % motivo)
        return False
    # Datos personales que se subieron hace tiempo: salen del repositorio y se quedan en este equipo.
    _git("rm", "--cached", "--quiet", "--ignore-unmatch", "--", *PERSONALES)
    # Con -A: si una pasada anterior subio mas partes, las que sobran tambien se quitan. Y nunca la carpeta
    # entera: el repositorio es publico y solo estos ficheros llevan tapado lo personal.
    ordenes = (("add", "-A", "--", "%s/%s" % (CARPETA.name, RESULTADOS)),
               ("commit", "-m", "resultado de la prueba global (%s)" % sys.platform), ("push",))
    for orden in ordenes:
        codigo, dicho = _git(*orden)
        if codigo != 0:
            decir("   git %s ha fallado:\n%s" % (orden[0], dicho))
            return False
    return True


def _escribir_resultado(prueba: Prueba) -> List[Path]:
    """El resultado hasta ahora; vacio si el sistema no deja escribirlo (lo tiene abierto un editor o un antivirus)."""
    motivo = ""
    for _ in range(5):
        try:
            return escribir_partes(componer(prueba))
        except OSError as exc:
            motivo = str(exc)
            time.sleep(1)
    decir("   No he podido escribir el resultado: %s" % motivo)
    return []


def _final(prueba: Prueba) -> None:
    partes = _escribir_resultado(prueba)
    if not partes:
        decir(" No se ha perdido nada: cierra lo que tenga abierto ese fichero, vuelve a abrir la prueba y di que si a continuar.")
        return
    titulo("HEMOS TERMINADO")
    decir(_resumen(prueba))
    decir("\n El resultado esta en la carpeta resultado_prueba_global:")
    for parte in partes:
        decir("   %s (%.1f MB)" % (parte.name, parte.stat().st_size / 1e6))
    decir("\n He quitado tu nombre, tu carpeta, los correos y los titulos de tus ventanas, pero el repositorio es publico:")
    decir(" si quieres, abre el fichero y miralo antes de subirlo.")
    shutil.rmtree(prueba.trabajo, ignore_errors=True)  # todo lo suyo esta ya en el resultado
    _ofrecer_subirlo()


def _ofrecer_subirlo() -> None:
    if confirma("\n Lo subo ahora a GitHub?", por_defecto=False) and subir():
        decir(" Subido. Ya puedes decirle a Claude que mire el resultado de la prueba global.")
        return
    decir("\n Para subirlo mas tarde, vuelve a abrir la prueba y no la empieces de cero. O tu, desde la carpeta de JARVIS:")
    decir("   git add -A \"%s/%s\"" % (CARPETA.name, RESULTADOS))
    decir("   git commit -m \"resultado de la prueba global\" -- resultado_prueba_global")
    decir("   git pull\n   git push")


# ============================================================================
# LA PRUEBA
# ============================================================================


def _mantener_despierto() -> None:
    """Que el equipo no se duerma ni apague la pantalla mientras dura la prueba."""
    try:
        if ES_WINDOWS:
            nucleo = getattr(ctypes, "windll").kernel32
            nucleo.SetThreadExecutionState(0x80000000 | 0x00000001 | 0x00000002)
            # Sin "edicion rapida": un clic en la consola la dejaria parada hasta pulsar una tecla.
            nucleo.SetConsoleMode(nucleo.GetStdHandle(-10), 0x0080 | 0x0007)
        elif ES_MAC:
            subprocess.Popen(["caffeinate", "-dims", "-w", str(os.getpid())], stdin=subprocess.DEVNULL)
    except (OSError, AttributeError) as exc:
        decir(" No he podido evitar que el equipo se duerma (%s): mira que no lo haga." % exc)


def hacer(prueba: Prueba, paso: Paso) -> None:
    """Hace un paso y anota como ha ido. Un fallo, del tipo que sea, no para la prueba."""
    empezo = time.monotonic()
    try:
        estado, detalle = paso.funcion(prueba)
    except KeyboardInterrupt:
        estado, detalle = SALTADO, "interrumpido con Ctrl+C"
    except Exception as exc:
        estado, detalle = FALLO, "%s: %s" % (type(exc).__name__, exc)
        (prueba.trabajo / ("99_error_%s.log" % paso.clave)).write_text(traceback.format_exc(), encoding="utf-8")
    prueba.pasos[paso.clave] = {"estado": estado, "detalle": detalle, "segundos": time.monotonic() - empezo}
    prueba.guardar()
    decir("\n   [%s] %s" % (estado, detalle))


def _presentar(numero: int, total: int, paso: Paso) -> bool:
    """Explica el paso y, si necesita a la persona, espera a que este lista. False si lo salta."""
    titulo("PASO %d DE %d: %s" % (numero, total, paso.nombre.upper()))
    decir(" QUE HACE:       %s\n QUE HACES TU:   %s\n TARDA:          %s\n" % (paso.que_hace, paso.que_haces, paso.tarda))
    if not paso.atendido:
        return True
    return preguntar(" Enter para empezar (o escribe 'saltar'): ").lower() != "saltar"


def _a_solas() -> None:
    titulo("A PARTIR DE AQUI NO TE NECESITO")
    decir(" Lo que queda se hace solo, de una a dos horas. Antes de irte:")
    decir("   - Guarda tu trabajo y cierra el navegador entero, %s, la calculadora y los programas que has escrito." % (
        "TextEdit" if ES_MAC else "el Bloc de notas"))
    decir("   - No bloquees la pantalla ni toques el raton o el teclado: se abriran y cerraran ventanas.")
    decir("   - Deja el ordenador enchufado.")
    preguntar("\n Pulsa Enter y dejalo trabajar. ")


def _empezar_o_seguir(seguir: bool) -> Optional[Prueba]:
    """La prueba que estaba a medias o una nueva; None si se prefiere no borrar el resultado que ya hay."""
    a_medias = Prueba.recuperar()
    if a_medias is not None and (
            seguir or confirma(" Hay una prueba a medias con %d pasos hechos. La continuo?" % len(a_medias.pasos))):
        return a_medias
    if any(CARPETA.glob(RESULTADOS)) and not confirma(
            " Ya hay un resultado en resultado_prueba_global. Empiezo de cero y lo borro?", por_defecto=False):
        return None
    shutil.rmtree(TRABAJO, ignore_errors=True)  # solo la carpeta de trabajo de esta prueba
    prueba = Prueba(empezada=time.strftime("%Y-%m-%d %H:%M"))
    prueba.guardar()
    return prueba


def _con_el_python_del_proyecto(*argumentos: str) -> None:
    """Si hay entorno virtual y no se esta usando, se relanza con el: es donde estan los paquetes."""
    if sys.prefix == sys.base_prefix and _interprete() != sys.executable:
        sys.exit(subprocess.call([_interprete(), str(Path(__file__).resolve()), *argumentos]))


def tapar(carpeta: Path) -> None:
    """Quita lo personal de los ``.txt`` de una carpeta que se va a publicar."""
    for fichero in sorted(carpeta.glob("*.txt")):
        fichero.write_text(redactar(fichero.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")


def main() -> int:
    ajustar = getattr(sys.stdout, "reconfigure", None)
    if ajustar is not None:
        ajustar(errors="replace")
    if tuple(sys.version_info[:2]) < (3, 14):
        decir("Hace falta Python 3.14 o superior: https://www.python.org/downloads/")
        return 1
    if sys.argv[1:2] == ["--tapar"]:
        tapar(Path(sys.argv[2]))
        return 0
    _con_el_python_del_proyecto(*sys.argv[1:])
    colgar = getattr(signal, "SIGHUP", None)
    if colgar is not None:
        signal.signal(colgar, _al_cerrar_la_ventana)
    sys.path.insert(0, str(RAIZ))
    os.chdir(RAIZ)
    titulo("PRUEBA GLOBAL DE JARVIS")
    decir(" Se hace una sola vez. Primero te necesito unos 15 minutos; despues trabaja sola.\n"
          " En cada paso te digo que hace y que tienes que hacer tu. Si algo falla, lo apunto y sigo.\n"
          " Si cierras la ventana, al volver a abrirla sigue por donde iba.\n")
    prueba = _empezar_o_seguir("--seguir" in sys.argv)
    if prueba is None:
        decir(" De acuerdo: no toco nada. El resultado que ya tienes sigue en resultado_prueba_global.")
        _ofrecer_subirlo()
        return 0
    _mantener_despierto()
    todos, solo = pasos(), False
    for numero, paso in enumerate(todos, 1):
        if paso.clave in prueba.pasos:
            continue
        if not paso.atendido and not solo:
            solo = True
            _a_solas()
        if _presentar(numero, len(todos), paso):
            hacer(prueba, paso)
        else:
            prueba.pasos[paso.clave] = {"estado": SALTADO, "detalle": "lo has saltado tu", "segundos": 0}
            prueba.guardar()
        _escribir_resultado(prueba)  # si se corta, ya hay un resultado que subir
        if paso.clave == "dependencias":
            _con_el_python_del_proyecto("--seguir")  # el instalador puede acabar de crear el entorno
    _final(prueba)
    return 0


if __name__ == "__main__":
    sys.exit(main())
