# -*- coding: ascii -*-
"""
Prueba global de JARVIS: se abre una vez, lo hace todo sola y sube el resultado a GitHub.

Se abre con doble clic en ``prueba_global.bat`` (Windows) o ``prueba_global.command``
(macOS), y no hace falta nadie delante: baja la ultima version de JARVIS, instala lo que
falte, pasa todas las pruebas, le da ordenes a JARVIS y mira ella misma si han hecho lo que
debian. Ningun fallo la para: se anota y se sigue. Lo que se cuelga, se corta.

Al acabar sube el resultado y espera: en cuanto hay correcciones en GitHub vuelve a empezar con
ellas, las veces que haga falta, hasta que salga todo bien. Cada pasada va en su propio proceso
y no puede durar mas de ``LIMITE_PASADA``. Si se cierra a medias, al volver a abrirla sigue por
donde iba.

El resultado queda en ``resultado_prueba_global/``: ``resultado_windows_01.txt`` o
``resultado_macos_01.txt`` (resumen, fallos y salidas) y, si no cabe en ``LIMITE_PARTE``,
``..._02.txt``, ``..._03.txt``... El de cada sistema no toca el del otro.
Lo que lleva quitado esta en ``redactar``; ``--tapar CARPETA`` se lo quita a los ``.txt``
de otra carpeta (lo usa ``cerrar_unidad.bat`` con ``salidas_windows``).

Solo usa la biblioteca estandar: tiene que poder arrancar aunque falte todo lo demas.
"""

from __future__ import annotations

import ctypes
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
import time
import traceback
import unicodedata
import urllib.request
import xml.etree.ElementTree as ElementTree
from contextlib import contextmanager
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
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
LIMITE_GRUPO, LIMITE_VENTANAS, LIMITE_FICHERO = 45 * MINUTO, 45 * MINUTO, 15 * MINUTO
# Por muchas pruebas que se cuelguen, un paso acaba: lo que quede sin pasar se dice.
LIMITE_PASO, LIMITE_ORDENES = 120 * MINUTO, 40 * MINUTO
# Lo que puede durar una pasada entera: despues no empieza mas pasos y, con media hora mas, se corta. Pasadas, las
# que hagan falta.
LIMITE_PASADA = 180 * MINUTO
# Con lo que acaba una pasada que ha llegado al final y deja algo que corregir.
CON_FALLOS = 3
# Lo que puede durar una sola prueba. Al pasarse falla ella y siguen las demas (``tests/conftest.py``); si no se deja,
# un minuto despues pytest escribe donde estaba y se cierra, y su carpeta se repite fichero a fichero.
COLGADA, COLGADA_VENTANAS = 5 * MINUTO, 10 * MINUTO
# Un programa que no escribe nada en ``CALLADO`` esta colgado; al que ya ha dejado su informe solo le queda cerrarse.
CALLADO, CIERRE = 10 * MINUTO, 2 * MINUTO
# Un fichero que no se puede ni cargar cuenta como fallo y no deja sin pasar los demas de su carpeta.
PYTEST = ("-m", "pytest", "-v", "-rfEs", "-p", "no:cacheprovider", "--continue-on-collection-errors", "--durations=10",
          "-o", "faulthandler_exit_on_timeout=true")
# Las que piden permiso para tocar el equipo de verdad.
DE_VERDAD = {"JARVIS_TEST_GUI_REAL": "1", "JARVIS_TEST_DESPLIEGUE_REAL": "1"}
# Recorre el disco entero: solo se lanza a mano.
NUNCA = {"test_escaneo_volumenes_locales_completo_entorno_real.py"}
VOZ_ELEGIDA = RAIZ / "data" / "voice_preference.json"
MODELOS = ("llama3:latest", "qwen3-vl:8b", "qwen3-vl:8b-instruct")
# Donde lo deja cada instalacion, por si esta consola se abrio antes de instalarlo.
OLLAMA = (os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe"),
          "/Applications/Ollama.app/Contents/Resources/ollama", "/opt/homebrew/bin/ollama", "/usr/local/bin/ollama")

Veredicto = Tuple[str, str]


# ============================================================================
# PANTALLA
# ============================================================================


def decir(texto: str = "") -> None:
    print(texto, flush=True)


def titulo(texto: str) -> None:
    decir("\n" + "=" * 78 + "\n " + texto + "\n" + "=" * 78)


def _llano(texto: str) -> str:
    """En minusculas y sin tildes, para comparar."""
    return "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if not unicodedata.combining(c))


# ============================================================================
# ESTADO: LO HECHO SE GUARDA DESPUES DE CADA PASO
# ============================================================================


@dataclass
class Prueba:
    """Una pasada de la prueba: que pasos se han hecho, que ha ido pasando y donde estan las salidas."""

    empezada: str = ""
    # El codigo con el que se empezo: con otro, lo hecho ya no vale y se empieza de cero.
    version: str = ""
    pasos: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    notas: List[str] = field(default_factory=list)
    # Grupos de pruebas ya pasados (bien, mal, saltadas): al continuar no se repiten.
    grupos: Dict[str, List[int]] = field(default_factory=dict)
    trabajo: Path = TRABAJO

    @property
    def fichero(self) -> Path:
        return self.trabajo / "estado.json"

    def guardar(self) -> None:
        self.trabajo.mkdir(parents=True, exist_ok=True)
        datos = {"empezada": self.empezada, "version": self.version, "pasos": self.pasos, "notas": self.notas,
                 "grupos": self.grupos}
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
            return cls(str(datos["empezada"]), str(datos["version"]), dict(datos["pasos"]), list(datos["notas"]),
                       dict(datos["grupos"]), trabajo)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def anotar(self, texto: str) -> None:
        """Algo que conviene leer en el resumen."""
        self.notas.append(texto)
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


def _cortar_y_seguir(proceso: subprocess.Popen) -> None:
    _cortar(proceso)
    try:
        proceso.wait(timeout=30)
    except subprocess.TimeoutExpired:
        decir("      no se deja cerrar: sigo con lo siguiente")


# pytest escribe el nombre de cada prueba antes de empezarla.
_UNA_PRUEBA = re.compile(r"(?m)^([^\s:]{1,300}\.py::[^\s\[]{1,300})")


def _prueba_en_marcha(registro: Path) -> str:
    """La ultima prueba que ha empezado, segun lo que lleva escrito pytest; vacio si no hay ninguna."""
    try:
        with open(registro, "rb") as fichero:
            fichero.seek(max(0, os.fstat(fichero.fileno()).st_size - 100_000))
            vistas = _UNA_PRUEBA.findall(fichero.read().decode("utf-8", "replace"))
    except OSError:
        return ""
    return vistas[-1] if vistas else ""


class _Registro:
    """La salida de un programa en marcha: cuando ha escrito por ultima vez y en que anda."""

    def __init__(self, ruta: Path) -> None:
        self.ruta, self.escrito = ruta, time.monotonic()
        self._tamano = 0

    def mirar(self) -> None:
        """Apunta si ha escrito algo desde la ultima vez."""
        try:
            with open(self.ruta, "rb") as fichero:  # abierto: en Windows, el tamano de la carpeta va con retraso
                tamano = os.fstat(fichero.fileno()).st_size
        except OSError:  # un antivirus que lo esta mirando: ya se vera a la siguiente
            return
        if tamano != self._tamano:
            self._tamano, self.escrito = tamano, time.monotonic()

    def como_va(self, lleva: float) -> str:
        """Cuanto lleva y, si es pytest, que prueba esta pasando y desde cuando."""
        sigue, prueba = "sigue en marcha (%d min %02d s)" % divmod(int(lleva), 60), _prueba_en_marcha(self.ruta)
        if not prueba:
            return sigue
        return "%s, y %d s con %s" % (sigue, time.monotonic() - self.escrito, prueba)


def _espera(proceso: subprocess.Popen, registro: _Registro, limite: float, callado: float,
            informe: Optional[Path]) -> Optional[int]:
    """Codigo de salida, o None si se ha tenido que cortar: por pasar de ``limite``, por llevar ``callado`` segundos
    sin escribir nada o por no cerrarse con su ``informe`` ya hecho. Ensena que sigue vivo y en que anda."""
    empezo = avisado = time.monotonic()
    fin = empezo + limite
    try:
        while proceso.poll() is None:
            ahora = time.monotonic()
            registro.mirar()
            if informe is not None and informe.exists():
                fin, informe = min(fin, ahora + CIERRE), None
            if ahora > min(fin, registro.escrito + callado):
                _cortar_y_seguir(proceso)
                return None
            if ahora - avisado >= 15:
                avisado = ahora
                decir("      ... " + registro.como_va(ahora - empezo))
            time.sleep(0.5)
    except KeyboardInterrupt:
        _cortar(proceso)
        raise
    return proceso.returncode


def ejecutar(prueba: Prueba, nombre: str, orden: Sequence[str], limite: float = 10 * MINUTO, callado: float = CALLADO,
             informe: Optional[Path] = None, **entorno: str) -> Optional[int]:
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
        codigo = _espera(proceso, _Registro(prueba.trabajo / (nombre + ".log")), limite, callado, informe)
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
    # -u: lo que escribe llega al fichero al momento, y asi se sabe que no esta colgado.
    return [_interprete(), "-u", *argumentos]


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


def _sin_acabar(registro: Path, codigo: Optional[int], entero: bool) -> str:
    """Por que pytest no ha acabado como debia."""
    if entero:
        return "las pruebas han acabado, pero pytest no se cerraba y lo he cortado"
    colgada = _prueba_en_marcha(registro)
    return "pytest no ha terminado (%s)%s. Mira su salida." % (
        "cortado" if codigo is None else "codigo %s" % codigo, ": se quedo en " + colgada if colgada else "")


def pasar_pruebas(prueba: Prueba, nombre: str, rutas: Sequence[str], limite: float, **entorno: str) -> Dict[str, Any]:
    """Pasa pytest a ``rutas`` en un proceso aparte: si se cuelga o se rompe, los demas siguen."""
    junit = prueba.trabajo / (nombre + ".xml")
    junit.unlink(missing_ok=True)
    una = COLGADA_VENTANAS if DE_VERDAD.keys() <= entorno.keys() else COLGADA
    orden = python(*PYTEST, "-o", "faulthandler_timeout=%d" % (una + MINUTO), "--junitxml=%s" % junit, *rutas)
    decir("   %s" % nombre)
    codigo = ejecutar(prueba, nombre, orden, limite, una + 2 * MINUTO, junit, **entorno)
    cuenta = leer_junit(junit)
    # 0: todo bien. 1: hay fallos, ya contados. 5: no habia pruebas. Cortado con su informe hecho: solo le quedaba
    # cerrarse. Cualquier otra cosa es que pytest no ha llegado a arrancar o no ha acabado.
    acabado = codigo in (0, 5) or (codigo == 1 and cuenta["mal"] > 0) or codigo is None
    cuenta["entero"] = junit.exists() and acabado
    if codigo is None or not cuenta["entero"]:
        cuenta["mal"] += 1
        cuenta["fallos"].append("%s: %s" % (
            nombre, _sin_acabar(prueba.trabajo / (nombre + ".log"), codigo, cuenta["entero"])))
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
        if nombre in prueba.grupos or time.monotonic() > fin:
            continue
        try:
            cuenta = _pasar_grupo(prueba, nombre, rutas, limite, fin, **entorno)
        except KeyboardInterrupt:  # solo se salta lo que estaba en marcha
            prueba.anotar("[%s] %s: saltado con Ctrl+C" % (SALTADO, nombre))
            continue
        prueba.grupos[nombre] = [cuenta["bien"], cuenta["mal"], cuenta["saltadas"]]
        prueba.guardar()
    hechos = [prueba.grupos[nombre] for nombre, _rutas in grupos if nombre in prueba.grupos]
    bien, mal, saltadas = (sum(cuenta[i] for cuenta in hechos) for i in range(3))
    detalle = "%d bien, %d mal, %d saltadas" % (bien, mal, saltadas)
    if len(hechos) < len(grupos):
        detalle += "; SIN PASAR: " + ", ".join(n for n, _rutas in grupos if n not in prueba.grupos)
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


def _contesta(orden: Sequence[str], limite: float = 30, **entorno: str) -> Tuple[Optional[int], str]:
    """(codigo, lo que contesta) de una orden corta; codigo None si no esta instalada o no acaba.

    Los avisos solo cuentan si acaba mal: uno de git, pegado a lo que contestaba, dejo un resultado sin subir.
    A un fichero y no a una tuberia: si deja algo en marcha con la tuberia abierta, leerla no acabaria nunca.
    """
    with tempfile.TemporaryFile() as salida, tempfile.TemporaryFile() as avisos:
        try:
            proceso = _lanzar(orden, stdin=subprocess.DEVNULL, stdout=salida, stderr=avisos,
                              env={**os.environ, **entorno}, creationflags=SIN_CONSOLA)
        except OSError as exc:
            return None, type(exc).__name__
        try:
            codigo = proceso.wait(timeout=limite)
        except subprocess.TimeoutExpired:
            _cortar(proceso)
            return None, "no contesta en %.0f s" % limite
        dicho = b""
        for fichero in (salida,) if codigo == 0 else (salida, avisos):
            fichero.seek(0)
            dicho += fichero.read() + b"\n"
        return codigo, dicho.decode("utf-8", "replace").strip()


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
        "Tarjeta grafica: %s" % _linea_de(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"]),
    ]
    (prueba.trabajo / "00_equipo.log").write_text("\n".join(datos) + "\n", encoding="utf-8")
    decir("   " + "\n   ".join(datos[:6]))
    return OK, datos[0]


@contextmanager
def _ollama_abierto() -> Iterator[None]:
    """Con Ollama abierto mientras se miran o se descargan sus modelos.

    Si esta cerrado lo abre, sin ventana, y lo cierra al acabar. A proposito: despues
    tiene que abrirlo JARVIS solo, que es como lo usa quien lo instala.
    """
    programa = next((ruta for ruta in (shutil.which("ollama") or "", *OLLAMA) if os.path.isfile(ruta)), None)
    if programa is None or _modelos_de_ollama() is not None:
        yield
        return
    decir("   Ollama esta cerrado: lo abro yo.")
    proceso = _lanzar([programa, "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL, creationflags=SIN_CONSOLA)
    try:
        limite = time.monotonic() + MINUTO
        while _modelos_de_ollama() is None and proceso.poll() is None and time.monotonic() < limite:
            time.sleep(1)
        yield
    finally:
        _cortar(proceso)


_COMPROBAR_DEPENDENCIAS = (
    "import importlib.util as u, sys; p='docs/requirements/install_jarvis.py';"
    "s=u.spec_from_file_location('i', p); m=u.module_from_spec(s); s.loader.exec_module(m);"
    "m.verificar_imports(); m.comprobar_modelo_de_voz();"
    "print('\\n'.join(['ERROR: '+x for x in m.problemas]+['AVISO: '+x for x in m.avisos])); sys.exit(2 if m.problemas else 1 if m.avisos else 0)"
)


def _faltan_modelos() -> List[str]:
    instalados = _modelos_de_ollama()
    if instalados is None:
        return ["AVISO: Ollama no esta instalado o no contesta: sin el, JARVIS solo entiende las ordenes directas"]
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
    with _ollama_abierto():
        decir("   Compruebo los paquetes de Python uno a uno...")
        faltan = _lo_que_falta(prueba, "01_dependencias")
        if not faltan:
            return OK, "no falta nada"
        decir("\n   Falta esto y lo instalo ahora. Si son modelos, son varios GB:\n   " + "\n   ".join(faltan))
        instalador = str(RAIZ / "docs" / "requirements" / "install_jarvis.py")
        # Descargar un paquete de varios GB no escribe nada hasta que acaba.
        codigo = ejecutar(prueba, "02_instalacion", python(instalador, "--si"), 180 * MINUTO, 45 * MINUTO)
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
    decir("\n   Sigo sin ellos: lo que los necesite saldra mal. Se conceden una sola vez, en Ajustes del Sistema >\n"
          "   Privacidad y seguridad, activando Terminal, y valen al volver a abrirlo.")
    return FALLO, "; ".join(faltan)


# Los titulos solo se miran para saber que se ha abierto: no se guardan en ningun sitio.
_VER_VENTANAS = (
    "import json\n"
    "from src.desktop.monitor_topology import get_current_topology, resolve_monitor_reference\n"
    "from src.desktop.platform_contract import get_desktop_platform\n"
    "e = get_desktop_platform()\n"
    "r = resolve_monitor_reference('pantalla 2', get_current_topology(e))\n"
    "dos = r.display.display_id if r.resolved else None\n"
    "nombre = lambda w: w.title + ' | ' + w.app_identity\n"
    "v = [[nombre(w), dos is not None and w.display_id == dos] for w in e.list_windows().unwrap()]\n"
    "todas = [nombre(w) for w in e.list_windows(visible_only=False).unwrap()]\n"
    "print('VENTANAS ' + json.dumps({'hay_dos': dos is not None, 'ventanas': v, 'todas': todas}))"
)
# Por el nombre del programa: "notepad++" es otro.
EDITOR, CALCULADORA = r"\bnotepad\.exe|textedit", r"calculadora|calculator|\bcalc\.exe"
# Lo que puede tardar una pagina en ponerle titulo a su ventana.
ESPERA_DE_VENTANAS = 30.0
_NO_CONTESTA = re.compile(r"no entendi|todavia no|no responde|\berror\b")
_HORA = re.compile(r"\b(\d{1,2})(?::|\.| y | horas y )(\d{2})\b")

Escritorio = Dict[str, Any]


def _mirar_ventanas() -> Escritorio:
    """Las ventanas que se ven (titulo y programa, y si estan en la pantalla 2), ``todas`` y si hay una pantalla 2.

    ``todas`` es None si no se han podido mirar.
    """
    codigo, texto = _contesta(python("-c", _VER_VENTANAS), MINUTO)
    for linea in texto.splitlines():
        if linea.startswith("VENTANAS "):
            visto = json.loads(linea[len("VENTANAS "):])
            return {**visto, "ventanas": [(_llano(nombre), en_la_dos) for nombre, en_la_dos in visto["ventanas"]],
                    "todas": [_llano(nombre) for nombre in visto["todas"]]}
    decir("   (No he podido mirar las ventanas: codigo %s)" % codigo)
    return {"hay_dos": False, "ventanas": [], "todas": None}


def _puede_ser_tuyo(escritorio: Escritorio, programa: str) -> bool:
    """Si ese programa ya estaba abierto o no se puede saber: entonces ni se abre ni se cierra."""
    if escritorio["todas"] is None:
        return True
    if programa == EDITOR:  # un documento minimizado o en otro escritorio tambien cuenta
        return any(re.search(programa, nombre) for nombre in escritorio["todas"])
    return _cuantas(escritorio, programa) > 0  # Windows deja escondida la calculadora despues de cerrarla


def _cuantas(escritorio: Escritorio, cual: str, solo_en_la_dos: bool = False) -> int:
    """Cuantas ventanas abiertas son de ``cual``."""
    return sum(1 for nombre, en_la_dos in escritorio["ventanas"]
               if re.search(cual, nombre) and (en_la_dos or not solo_en_la_dos))


def _dice_la_hora(dicho: str) -> bool:
    """Si la frase lleva la hora que es ("10:35", "10 y 35"), de 12 o de 24, con dos minutos de margen."""
    ahora = time.localtime()
    minutos = ahora.tm_hour * 60 + ahora.tm_min
    return any(abs((int(hora) * 60 + int(minuto) - minutos + 360) % 720 - 360) <= 2 for hora, minuto in _HORA.findall(dicho))


def _en_la_pantalla_2(dicho: str, _antes: Escritorio, ahora: Escritorio) -> bool:
    if ahora["hay_dos"]:  # puede salir alli porque se quedo alli la ultima vez, y JARVIS decir que ha fallado
        return _cuantas(ahora, CALCULADORA, solo_en_la_dos=True) > 0 and "ha fallado" not in dicho
    return re.search(r"\bno\b", dicho) is not None


@dataclass(frozen=True)
class Orden:
    """Una orden y como se sabe, sin nadie mirando, si ha hecho lo que debia.

    ``cumple`` recibe lo que ha contestado JARVIS y las ventanas de antes y de despues.
    Si ``programa`` ya estaba abierto al empezar, la orden no se da: puede ser trabajo tuyo.
    """

    frase: str
    deberia: str
    cumple: Callable[[str, Escritorio, Escritorio], bool]
    contestar: bool = False  # hay que decirle que si
    programa: str = ""


def _ultimo_resumen(prueba: Prueba, nombre: str, codigo: Optional[int]) -> str:
    """Lo que el programa dice de si mismo en su ultima linea ``RESUMEN: ``."""
    salida = (prueba.trabajo / (nombre + ".log")).read_text(encoding="utf-8", errors="replace")
    resumen = [linea.partition(": ")[2] for linea in salida.splitlines() if linea.startswith("RESUMEN: ")]
    return resumen[-1] if resumen else "no ha terminado (codigo %s)" % codigo


def _ordenes() -> List[Orden]:
    editor = "TextEdit" if ES_MAC else "el bloc de notas"
    return [
        Orden("que puedes hacer", "dice lo que sabe hacer", lambda dicho, _antes, _ahora: "abrir" in dicho),
        Orden("abre " + editor, "se abre una ventana",
              lambda _dicho, antes, ahora: _cuantas(ahora, EDITOR) == _cuantas(antes, EDITOR) + 1, programa=EDITOR),
        Orden("abre " + editor, "no abre otra: ya estaba",
              lambda _dicho, antes, ahora: 1 <= _cuantas(ahora, EDITOR) == _cuantas(antes, EDITOR), programa=EDITOR),
        Orden("cierra " + editor, "pregunta, digo que si y se cierra",
              lambda _dicho, _antes, ahora: _cuantas(ahora, EDITOR) == 0, contestar=True, programa=EDITOR),
        Orden("abre la calculadora en la pantalla 2", "sale en la segunda pantalla; si no la hay, lo dice",
              _en_la_pantalla_2, programa=CALCULADORA),
        Orden("cierra la calculadora", "pregunta, digo que si y se cierra",
              lambda _dicho, _antes, ahora: _cuantas(ahora, CALCULADORA) == 0, contestar=True, programa=CALCULADORA),
        Orden("abre el zampabollos galactico", "dice que no lo encuentra, sin cambiarlo por otra cosa, o pregunta",
              lambda dicho, _antes, _ahora: re.search(r"\bno\b|\?", dicho) is not None
              and re.search(r"no encontrad[ao]: (?!.*zampabollos)", dicho) is None),
        Orden("cuentame un chiste corto", "contesta el modelo, con una frase",
              lambda dicho, _antes, _ahora: len(dicho.split()) >= 5 and not _NO_CONTESTA.search(dicho)),
        Orden("que hora es", "dice la hora que es", lambda dicho, _antes, _ahora: _dice_la_hora(dicho)),
        Orden("cambia la voz a dora", "la voz elegida es la de Dora",
              lambda _dicho, _antes, _ahora: VOZ_ELEGIDA.is_file() and b"dora" in VOZ_ELEGIDA.read_bytes()),
        Orden("que aplicaciones uso mas", "dice como va el perfil de uso",
              lambda dicho, _antes, _ahora: "primer plano" in dicho),
        Orden("abre youtube", "se abre YouTube en el navegador",
              lambda _dicho, _antes, ahora: _cuantas(ahora, "youtube") > 0),
        Orden("busca gatos en internet", "se abre la busqueda en el navegador",
              lambda _dicho, _antes, ahora: _cuantas(ahora, "gatos") > 0),
    ]


def _una_orden(prueba: Prueba, jarvis: Any, orden: Orden, antes: Escritorio) -> Tuple[bool, Escritorio]:
    """Da la orden y mira si se ha hecho. Devuelve si ha ido bien y como ha quedado el escritorio."""
    decir("\n   ORDEN:     %s\n   DEBERIA:   %s" % (orden.frase, orden.deberia))
    respuesta = jarvis.ordenar(orden.frase)
    pregunta = "?" in respuesta if orden.contestar else respuesta.rstrip().endswith("?")
    if pregunta:
        # Sin contestarla, la orden siguiente se tomaria por su respuesta.
        contestacion = "si" if orden.contestar else "no"
        respuesta += " [%s] -> %s" % (contestacion, jarvis.ordenar(contestacion))
    limite = time.monotonic() + ESPERA_DE_VENTANAS
    ahora = _mirar_ventanas()
    while not orden.cumple(_llano(respuesta), antes, ahora) and time.monotonic() < limite:
        time.sleep(1)
        ahora = _mirar_ventanas()
    bien = orden.cumple(_llano(respuesta), antes, ahora)
    decir("   CONTESTA:  %s\n   HA PASADO: %s" % (respuesta, "si" if bien else "NO"))
    prueba.anotar("[%s] orden '%s' -> '%s'%s" % (
        OK if bien else FALLO, orden.frase, respuesta, "" if bien else " | NO HA PASADO: " + orden.deberia))
    return bien, ahora


def _arrancar_jarvis(prueba: Prueba) -> Any:
    """JARVIS en marcha y manejado por teclado, o None si no arranca."""
    from tests.helpers.despliegue_real import JarvisPorTeclado

    decir("   Arranco JARVIS. La primera vez puede tardar varios minutos...")
    try:
        jarvis = JarvisPorTeclado(espera_arranque=10 * MINUTO)
    except (AssertionError, OSError) as exc:
        prueba.anotar("[%s] JARVIS no arranca: %s" % (FALLO, exc))
        return None
    prueba.anotar("[%s] al arrancar JARVIS, Ollama esta abierto sin que lo abra nadie" % (
        FALLO if _modelos_de_ollama() is None else OK))
    return jarvis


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
    ordenes, malas, dicho = _ordenes(), 0, []
    jarvis, visto = _arrancar_jarvis(prueba), _mirar_ventanas()
    if jarvis is None:
        return FALLO, "JARVIS no arranca: %d ordenes sin dar" % len(ordenes)
    tuyos = {orden.programa for orden in ordenes if orden.programa and _puede_ser_tuyo(visto, orden.programa)}
    fin = time.monotonic() + LIMITE_ORDENES
    for numero, orden in enumerate(ordenes):
        if time.monotonic() > fin:
            jarvis.liberar()
            return FALLO, "%d ordenes mal y %d sin dar por falta de tiempo" % (malas, len(ordenes) - numero)
        if orden.programa in tuyos:
            prueba.anotar("[%s] orden '%s': ya estaba abierto, o no se puede saber, y no lo toco" % (SALTADO, orden.frase))
            continue
        try:
            bien, visto = _una_orden(prueba, jarvis, orden, visto)
            malas += not bien
        except (AssertionError, OSError) as exc:
            malas += 1
            decir("   No ha contestado: lo anoto, lo vuelvo a arrancar y sigo con la siguiente.")
            prueba.anotar("[%s] orden '%s': %s" % (FALLO, orden.frase, exc))
            dicho += jarvis.salida
            jarvis.liberar()
            jarvis, visto = _arrancar_jarvis(prueba), _mirar_ventanas()
        (prueba.trabajo / "04_ordenes.log").write_text(
            "\n".join(dicho + (jarvis.salida if jarvis else [])), encoding="utf-8", errors="replace")
        if jarvis is None:
            return FALLO, "JARVIS se ha caido con '%s' y no vuelve a arrancar" % orden.frase
    jarvis.liberar()
    return (FALLO if malas else OK), "%d de %d ordenes mal" % (malas, len(ordenes))


def paso_voz(prueba: Prueba) -> Veredicto:
    """JARVIS se oye a si mismo: ni microfono, ni altavoces, ni nadie que lo escuche."""
    codigo = ejecutar(prueba, "05_voz", python("scripts/probar_voz.py"), 20 * MINUTO)
    return (OK if codigo == 0 else FALLO), _ultimo_resumen(prueba, "05_voz", codigo)


def paso_sin_ventanas(prueba: Prueba) -> Veredicto:
    if ES_WINDOWS:
        # Aplicaciones del ultimo escaneo, sin repetirlo: las usan las pruebas de la base real.
        # Tarda unos 4 minutos y solo escribe al acabar.
        codigo = ejecutar(prueba, "09_registrar_candidatos",
                          python("scripts/registrar_candidatos_inventario.py", "--volumen", "C:"),
                          30 * MINUTO, 30 * MINUTO, PROMPT="$P$G")
        if codigo != 0:
            prueba.anotar("[%s] registrar los programas del inventario: codigo %s" % (FALLO, codigo))
    return _pasar_grupos(prueba, grupos_sin_ventanas(), LIMITE_GRUPO)


def paso_con_ventanas(prueba: Prueba) -> Veredicto:
    return _pasar_grupos(prueba, grupos_con_ventanas(), LIMITE_VENTANAS, **DE_VERDAD,
                         JARVIS_APLICACIONES_ACEPTACION="calculadora")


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
    """Un paso: que hace y cuanto tarda."""

    clave: str
    nombre: str
    que_hace: str
    tarda: str
    funcion: Callable[[Prueba], Veredicto]


def pasos() -> List[Paso]:
    todos = [
        Paso("equipo", "Este ordenador", "Apunta el sistema y la version.", "unos segundos", paso_equipo),
        Paso("dependencias", "Lo que JARVIS necesita",
             "Comprueba los paquetes de Python, Ollama y sus modelos, e instala lo que falte.",
             "2 minutos; si hay que instalar, bastante mas", paso_dependencias),
        Paso("sin_ventanas", "Pruebas que no abren nada", "Pasa todas las pruebas de codigo, carpeta a carpeta.",
             "de 10 a 40 minutos", paso_sin_ventanas),
        Paso("con_ventanas", "Pruebas con ventanas de verdad",
             "Abre, mueve, calibra y cierra ventanas de prueba, el Bloc de notas y la calculadora.",
             "de 30 a 90 minutos", paso_con_ventanas),
        # Despues de las anteriores: dos ordenes dejan abierto el navegador, y alguna prueba lo necesita cerrado.
        Paso("ordenes", "Ordenes escritas", "Arranca JARVIS, le escribe trece ordenes y mira si las ha hecho.",
             "unos 9 minutos", paso_ordenes),
        Paso("voz", "La voz y el oido", "JARVIS dice unas frases y se escucha a si mismo, sin altavoces ni microfono.",
             "unos 3 minutos", paso_voz),
        Paso("medidas", "Medidas y diagnostico", "Mide el planificador y mira que hay en la carpeta del proyecto.",
             "unos 5 minutos", paso_medidas),
        Paso("automejora", "Automejora", "Mira si 'jarvis mejorate' esta configurado. No envia nada.", "un momento",
             paso_automejora),
    ]
    if ES_MAC:
        todos.insert(2, Paso("permisos", "Permisos de macOS", "Comprueba que Terminal puede manejar ventanas, ver la pantalla y oir.",
                             "unos segundos", paso_permisos))
    return todos


# ============================================================================
# RESULTADO
# ============================================================================

_RUTA_DE_USUARIO = re.compile(r"(?i)([a-z]:[\\/]{1,2}users[\\/]{1,2}|/users/|/home/)[^\\/\s\"'<>|:]{1,64}")
# El titulo de una ventana dice que correo o que documento hay abierto, y sale al describirla en un fallo.
_TITULO = re.compile(r"""(?i)(tit(?:le|ulo)["']?\s{0,3}[:=]\s{0,3})(["'])(?!JARVIS)(?:\\.|(?!\2)[^\\\n]){1,500}\2""")
_PROGRAMAS = re.compile(r"(?i)(lo que m[a\u00e1]s usas: )[^\n]{1,500}")
_CORREO = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,4}")
# Claves de servicios y contrasenas dentro de una direccion, por si algun programa las escribe.
_CLAVE = re.compile(r"\b(?:sk-|gh[pousr]_|github_pat_|hf_|AKIA|AIza|xox[abprs]-|(?i:bearer) )[A-Za-z0-9._~+/=-]{8,400}"
                    r"|(?<=://)[^\s/:@]{1,100}:[^\s/@]{1,200}(?=@)")
# Lo que hay en sus carpetas: el nombre de un documento tambien es personal.
_SUS_COSAS = re.compile(
    r"(?i)(<usuario>[\\/]{1,2}(?:onedrive[^\\/\n]{0,60}[\\/]{1,2})?(?:documents|documentos|desktop|escritorio|downloads|descargas"
    r"|pictures|im[a\u00e1]genes|music|m[u\u00fa]sica|videos|v[i\u00ed]deos|movies)[\\/]{1,2})[^\n\"'<>|]{1,300}")
_SEPARADOR = r"[\\/]{1,2}"


def redactar(texto: str) -> str:
    """Quita lo personal: claves, carpeta y nombre del usuario, lo que hay en sus carpetas, nombre e identificador del
    equipo, correos, titulos de ventana y que programas usa mas."""
    # Lo primero: el proyecto puede estar en el escritorio, y sus rutas hacen falta para leer los fallos.
    proyecto = _SEPARADOR.join(re.escape(parte.strip("\\/")) for parte in RAIZ.parts if parte.strip("\\/"))
    texto = _CLAVE.sub("<clave>", re.sub("(?i)" + proyecto, "<JARVIS>", texto))
    identificador = RAIZ / "data" / "machine_id"
    propios = {Path.home().name: "<usuario>", platform.node().split(".")[0]: "<equipo>",
               identificador.read_text(encoding="utf-8").strip() if identificador.is_file() else "": "<equipo>"}
    # Antes que las rutas: una carpeta con espacios ("Ana Maria") se quedaria a medias.
    for nombre, marca in propios.items():
        if len(nombre) >= 3:
            texto = re.sub(r"(?i)\b%s\b" % re.escape(nombre), lambda _hallado, puesta=marca: puesta, texto)
    texto = _PROGRAMAS.sub(r"\1<programas>", _TITULO.sub(r"\1\2<titulo>\2", texto))
    texto = _RUTA_DE_USUARIO.sub(lambda hallado: hallado.group(1) + "<usuario>", texto)
    return _CORREO.sub("<correo>", _SUS_COSAS.sub(r"\1<...>", texto))


def _seccion(nombre: str, texto: str) -> str:
    return "\n\n%s\n## %s\n%s\n%s" % ("#" * 78, nombre, "#" * 78, texto)


CABECERA = "RESULTADO DE LA PRUEBA GLOBAL DE JARVIS"


def _resumen(prueba: Prueba) -> str:
    lineas = [CABECERA, "Empezada: %s | Sistema: %s" % (prueba.empezada, sys.platform), ""]
    for paso in pasos():
        hecho = prueba.pasos.get(paso.clave, {"estado": "SIN HACER", "detalle": "", "segundos": 0})
        lineas.append("%-10s %-32s %6.0f s  %s" % (hecho["estado"], paso.nombre, hecho["segundos"], hecho["detalle"]))
    return "\n".join(lineas + ["", "LO QUE HA IDO PASANDO"] + (prueba.notas or ["(nada)"]))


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
    def nombre(numero: int) -> str:
        return "resultado_%s_%02d.txt" % (SISTEMA, numero)

    def _abrir(self, cabecera: str) -> None:
        self.rutas.append(self.carpeta / self.nombre(len(self.rutas) + 1))
        self._salida = open(self.rutas[-1], "wb")
        self._ocupado = self._salida.write(cabecera.encode("utf-8"))

    def escribir(self, linea: str) -> None:
        datos = linea.encode("utf-8", errors="replace")[: self.limite // 2]
        if self._ocupado + len(datos) > self.limite - self.AVISO:
            anterior = self.rutas[-1].name
            self._salida.write(("\n[CONTINUA EN %s]\n" % self.nombre(len(self.rutas) + 1)).encode("utf-8"))
            self.cerrar()
            self._abrir("[CONTINUACION DE %s]\n" % anterior)
        self._ocupado += self._salida.write(datos)

    def cerrar(self) -> None:
        self._salida.close()


def escribir_partes(trozos: Iterator[str], carpeta: Path, limite: int = LIMITE_PARTE) -> List[Path]:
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


def _git(*argumentos: str, **entorno: str) -> Tuple[Optional[int], str]:
    """Codigo y salida de git; None si no esta o no contesta. Sin consola, si pidiera una clave no la veria nadie."""
    return _contesta(["git", *argumentos], 5 * MINUTO, GIT_TERMINAL_PROMPT="0", **entorno)


def _version() -> str:
    """El codigo que hay ahora: cambia al bajar una correccion, pero no al guardar un resultado."""
    return _git("rev-parse", *("HEAD:" + ruta for ruta in (
        "src", "tests", "scripts", "main.py", "config", "data", "docs/requirements")))[1]


def _traer_lo_nuevo() -> bool:
    """Lo ultimo que haya en GitHub. Si estorban cambios de este equipo, los guarda aparte (``git stash``)."""
    if _git("fetch")[0] != 0 or _git("rev-parse", "@{u}")[0] != 0:
        return False
    if _git("rev-parse", "--verify", "MERGE_HEAD")[0] == 0:
        return False  # hay una mezcla tuya a medias: no se toca
    if _git("merge", "--no-edit", "@{u}")[0] == 0:
        return True
    _git("merge", "--abort")
    if _git("diff", "--quiet", "HEAD")[0] == 0:
        return False  # no hay cambios sin guardar: no es por eso
    _git("stash")
    decir("   Habia cambios sin guardar que estorbaban: estan aparte, en git stash. No se han perdido.")
    if _git("merge", "--no-edit", "@{u}")[0] == 0:
        return True
    _git("merge", "--abort")
    return False


def _commit_del_resultado(partes: Sequence[Path], indice: str) -> str:
    """Un commit con el resultado encima de lo que hay en GitHub; vacio si no se ha podido hacer.

    Con un indice aparte: ni la carpeta de trabajo, ni lo que haya preparado en git, ni la rama cambian.
    """
    solo_esto = "%s/%s" % (CARPETA.name, RESULTADOS)
    _git("read-tree", "@{u}", GIT_INDEX_FILE=indice)
    # Si una pasada anterior subio mas partes, las que sobran tambien se quitan.
    _git("rm", "--cached", "-f", "-q", "--ignore-unmatch", "--", solo_esto, GIT_INDEX_FILE=indice)
    puestos = []
    for parte in partes:
        contenido, ruta = _git("hash-object", "-w", "--no-filters", str(parte))[1], "%s/%s" % (CARPETA.name, parte.name)
        _git("update-index", "--add", "--cacheinfo", "100644,%s,%s" % (contenido, ruta), GIT_INDEX_FILE=indice)
        puestos.append("%s\t%s" % (contenido, ruta))
    arbol = _git("write-tree", GIT_INDEX_FILE=indice)[1]
    nuevo = _git("commit-tree", arbol, "-p", "@{u}", "-m", "resultado de la prueba global (%s)" % SISTEMA)[1]
    # Si algo de lo anterior ha fallado, el commit podria llevarse por delante el proyecto entero o no llevar el
    # resultado: se mira antes de subirlo.
    codigo, cambia = _git("diff", "--name-only", "@{u}", nuevo)
    lleva = _git("ls-tree", nuevo, CARPETA.name + "/")[1]
    bien = (codigo == 0 and bool(puestos) and all(fnmatchcase(ruta, solo_esto) for ruta in cambia.splitlines())
            and all(puesto in lleva for puesto in puestos))
    return nuevo if bien and re.fullmatch(r"[0-9a-f]{40,64}", nuevo) else ""


def subir(partes: Sequence[Path]) -> bool:
    """Sube solo el resultado de este sistema, sin forzar nada. Dice si ha llegado a GitHub.

    El repositorio es publico: ni tus cambios sin guardar ni los commits que aun no hayas subido van con el.
    """
    dicho = ""
    with tempfile.TemporaryDirectory() as aparte:
        for _ in range(3):  # si alguien sube algo a la vez, se prepara otra vez encima de eso
            _git("fetch")
            remoto, _, rama = _git("rev-parse", "--abbrev-ref", "@{u}")[1].partition("/")
            nuevo = _commit_del_resultado(partes, os.path.join(aparte, "indice"))
            if not (nuevo and rama):  # con un commit vacio, git entenderia que hay que borrar la rama
                dicho = "no se ha podido preparar el commit"
                continue
            codigo, dicho = _git("push", remoto, "%s:refs/heads/%s" % (nuevo, rama))
            if codigo == 0:
                return True
    decir("   git dice: %s" % dicho)
    return False


def _escribir_resultado(prueba: Prueba) -> List[Path]:
    """El resultado hasta ahora; vacio si el sistema no deja escribirlo (lo tiene abierto un editor o un antivirus)."""
    motivo = ""
    for _ in range(5):
        try:
            return escribir_partes(componer(prueba), prueba.trabajo)
        except OSError as exc:
            motivo = str(exc)
            time.sleep(1)
    decir("   No he podido escribir el resultado: %s" % motivo)
    return []


def _entregar(partes: Sequence[Path], trabajo: Path) -> bool:
    """Sube el resultado, borra lo de ``trabajo``, que ya esta en el, y lo deja tambien aqui, en su carpeta."""
    if not subir(partes):
        decir("\n No he podido subir el resultado: lo intentare otra vez. No se ha perdido nada, esta en %s." % trabajo)
        return False
    shutil.rmtree(trabajo, ignore_errors=True)
    for suelto in CARPETA.glob(RESULTADOS):
        if _git("ls-files", "--error-unmatch", "--", str(suelto))[0] != 0:
            suelto.unlink(missing_ok=True)  # de una pasada a medias: no dejaria bajar el bueno
    _traer_lo_nuevo()
    decir("\n RESULTADO SUBIDO A GITHUB.")
    return True


def _rescatar() -> bool:
    """Deja en ``TRABAJO`` el resultado del 25-12-2026, que se dio por subido sin estarlo y se borro. Dice si estaba.

    git lo tenia ya guardado en su almacen, aunque ningun commit lo lleve.
    shortcut: solo hace falta una vez, en el PC de Windows; quitarlo cuando ese resultado este en GitHub.
    """
    if not ES_WINDOWS or (TRABAJO / "estado.json").exists() or any(CARPETA.glob(RESULTADOS)):
        return False
    decir(" El resultado de la ultima prueba no llego a GitHub: lo busco en este equipo...")
    almacen = Path(_git("rev-parse", "--absolute-git-dir")[1]) / "lost-found"
    ya_estaba = almacen.exists()
    _git("fsck", "--connectivity-only", "--no-progress", "--lost-found")
    encontrados = []
    for suelto in (almacen / "other").glob("*"):
        with open(suelto, "rb") as fichero:
            if fichero.read(len(CABECERA)) == CABECERA.encode():
                encontrados.append(CABECERA.encode() + fichero.read())
    if not ya_estaba:
        shutil.rmtree(almacen, ignore_errors=True)
    if not encontrados:
        decir(" No lo encuentro: paso la prueba otra vez.")
        return False
    TRABAJO.mkdir(parents=True, exist_ok=True)
    parte = TRABAJO / _Partes.nombre(1)
    # La segunda linea dice cuando empezo: el ultimo.
    parte.write_bytes(max(encontrados, key=lambda texto: texto.split(b"\n", 2)[1]))
    return True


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


def _empezar_o_seguir() -> Prueba:
    """La prueba que se quedo a medias, si es de este mismo codigo; si no, una nueva."""
    a_medias, version = Prueba.recuperar(), _version()
    if a_medias is not None and a_medias.version == version:
        decir(" Sigo la prueba que se quedo a medias: %d pasos hechos." % len(a_medias.pasos))
        return a_medias
    shutil.rmtree(TRABAJO, ignore_errors=True)  # solo la carpeta de trabajo de esta prueba
    prueba = Prueba(empezada=time.strftime("%Y-%m-%d %H:%M"), version=version)
    prueba.guardar()
    return prueba


def _con_el_python_del_proyecto() -> None:
    """Si hay entorno virtual y no se esta usando, se relanza con el: es donde estan los paquetes."""
    if sys.prefix == sys.base_prefix and _interprete() != sys.executable:
        sys.exit(subprocess.call([_interprete(), str(Path(__file__).resolve()), *sys.argv[1:]]))


def _perfecta(prueba: Prueba) -> bool:
    """Si ha salido todo bien. La automejora no cuenta: necesita una clave de OpenAI."""
    return all(prueba.pasos.get(paso.clave, {}).get("estado") == OK for paso in pasos() if paso.clave != "automejora")


def _pasada() -> int:
    """La prueba entera, una vez, con el codigo que hay ahora. Deja el resultado en ``TRABAJO``."""
    prueba, fin = _empezar_o_seguir(), time.monotonic() + LIMITE_PASADA
    todos = pasos()
    for numero, paso in enumerate(todos, 1):
        if paso.clave in prueba.pasos or time.monotonic() > fin:
            continue
        titulo("PASO %d DE %d: %s" % (numero, len(todos), paso.nombre.upper()))
        decir(" %s Tarda %s.\n" % (paso.que_hace, paso.tarda))
        hacer(prueba, paso)
        partes = _escribir_resultado(prueba)  # si se corta, ya hay un resultado que subir
        if partes and paso.clave in ("sin_ventanas", "con_ventanas"):
            subir(partes)  # son los largos: asi se puede ir corrigiendo sin esperar al final
        if paso.clave == "dependencias":
            _con_el_python_del_proyecto()  # el instalador puede acabar de crear el entorno
    _escribir_resultado(prueba)
    titulo("PASADA ACABADA")
    decir(_resumen(prueba))
    return 0 if _perfecta(prueba) else CON_FALLOS


def _hasta_que_acabe(proceso: subprocess.Popen, limite: float = float("inf")) -> Optional[int]:
    """Con que codigo acaba, o None si pasa de ``limite``. Ctrl+C no es para este programa, sino para ese."""
    fin = time.monotonic() + limite
    while proceso.poll() is None and time.monotonic() < fin:
        try:
            time.sleep(1)
        except KeyboardInterrupt:
            if not ES_WINDOWS:  # en Windows ya le ha llegado: comparten la consola
                proceso.send_signal(signal.SIGINT)
    return proceso.poll()


def _lanzar_pasada() -> int:
    """Una pasada en otro proceso, con limite. Si no llega al final, el resultado dice por que."""
    with tempfile.TemporaryFile() as errores:
        proceso = _lanzar([sys.executable, str(Path(__file__).resolve()), "--pasada"], stderr=errores)
        codigo = _hasta_que_acabe(proceso, LIMITE_PASADA + 30 * MINUTO)
        if codigo in (0, CON_FALLOS):
            return codigo
        if codigo is None:
            _cortar_y_seguir(proceso)
        errores.seek(0)
        motivo = errores.read()[-5000:].decode("utf-8", "replace")
    TRABAJO.mkdir(parents=True, exist_ok=True)
    parte = TRABAJO / _Partes.nombre(1)
    hecho = parte.read_text(encoding="utf-8", errors="replace") if parte.is_file() else ""
    parte.write_text("%s\nLA PASADA NO HA LLEGADO AL FINAL (%s)\n%s\n\n%s" % (
        CABECERA, "cortada: se habia colgado" if codigo is None else "codigo %s" % codigo, redactar(motivo), hecho),
        encoding="utf-8")
    return CON_FALLOS


def _este_programa() -> str:
    return _git("rev-parse", "HEAD:scripts/prueba_global.py")[1]


def _hasta_que_salga_todo() -> None:
    """Pasa la prueba, sube el resultado y espera correcciones para pasarla otra vez, hasta que no falle nada."""
    este, ya_hecha = _este_programa(), _rescatar()
    while True:
        version = _version()
        codigo = CON_FALLOS if ya_hecha else _lanzar_pasada()
        ya_hecha = False
        while any(TRABAJO.glob(RESULTADOS)) and not _entregar(sorted(TRABAJO.glob(RESULTADOS)), TRABAJO):
            time.sleep(MINUTO)
        if codigo == 0:
            decir("\n TODO HA SALIDO BIEN. No queda nada que corregir.")
            return
        decir(" Espero a que haya correcciones en GitHub para empezar otra vez. No tienes que hacer nada.")
        while not (_traer_lo_nuevo() and _version() != version):
            time.sleep(MINUTO)
        decir(" Hay correcciones: empiezo otra vez con ellas.")
        if _este_programa() != este:
            # Tambien ha cambiado este programa: sigue el nuevo. Si no llega al final, continua este, que funciona.
            este = _este_programa()
            if _hasta_que_acabe(subprocess.Popen([sys.executable, str(Path(__file__).resolve())])) == 0:
                return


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
    _con_el_python_del_proyecto()
    colgar = getattr(signal, "SIGHUP", None)
    if colgar is not None:
        signal.signal(colgar, _al_cerrar_la_ventana)
    sys.path.insert(0, str(RAIZ))
    os.chdir(RAIZ)
    if sys.argv[1:2] == ["--pasada"]:
        return _pasada()
    titulo("PRUEBA GLOBAL DE JARVIS")
    decir(" Puedes irte: lo hace todo sola. Pasa las pruebas, sube el resultado a GitHub, espera las correcciones y vuelve\n"
          " a empezar con ellas, hasta que salga todo bien.\n"
          " Mientras tanto no uses el ordenador ni bloquees la pantalla: se abriran y cerraran ventanas solas.\n"
          " Si algo se cuelga, lo corto yo y sigo. Si cierras esta ventana, al volver a abrirla sigue por donde iba.\n\n"
          " Miro si hay una version mas nueva...")
    _mantener_despierto()
    if not _traer_lo_nuevo():
        decir(" No he podido mirarlo: sigo con la que hay.")
    _hasta_que_salga_todo()
    return 0


if __name__ == "__main__":
    sys.exit(main())
