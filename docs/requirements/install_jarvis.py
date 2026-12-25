#!/usr/bin/env python3
"""
Instalador de JARVIS para Windows y macOS.

Se lanza desde:
  - Windows: docs\\requirements\\jarvis_requirements.bat
  - macOS:   docs/requirements/jarvis_requirements.command (doble clic) o
             python3 docs/requirements/install_jarvis.py

Que hace, segun el sistema operativo detectado:
  1. Comprueba la version de Python (minimo 3.14: src/memory/conversation.py
     usa anotaciones que solo se resuelven con la evaluacion diferida de 3.14).
  2. macOS: crea y usa un entorno virtual en <proyecto>/.venv (Homebrew no
     permite instalar paquetes en el Python del sistema). Windows: usa el
     Python con el que se lanza, salvo que se pase --venv.
  3. Actualiza pip/setuptools/wheel.
  4. Instala torch (con CUDA en Windows si hay GPU NVIDIA; MPS en macOS).
  5. Instala docs/requirements/requirements.txt (los paquetes de cada SO se filtran por
     marcadores). Si la instalacion conjunta falla, reintenta paquete a
     paquete e informa de cuales fallan.
  6. Comprueba que cada modulo se importa. Solo es un error que falte lo que
     JARVIS necesita para arrancar; de lo demas avisa de lo que se pierde.
  7. Instala/arranca Ollama y descarga los modelos llama3, qwen3-vl:8b y
     qwen3-vl:8b-instruct.
  8. Descarga por adelantado el modelo Whisper "medium" y los pesos de
     OmniParser (icon_detect_v3) para que no se descarguen en el primer uso, y
     el modelo de voz si el clon se hizo sin Git LFS y solo trae un puntero.
  9. macOS: indica los permisos de privacidad necesarios.

Opciones:
  --si            responder si a todas las preguntas (instalar Ollama, etc.)
  --sin-modelos   no instalar Ollama ni descargar modelos
  --sin-gpu       instalar torch sin CUDA
  --venv          (Windows) usar tambien un entorno virtual en .venv
  --cuda cuXXX    indice CUDA de PyTorch (por defecto cu128)
"""
from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # docs/requirements/ -> raiz
REQUIREMENTS = Path(__file__).resolve().parent / "requirements.txt"
VENV_DIR = ROOT / ".venv"
IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

OLLAMA_MODELS = ["llama3", "qwen3-vl:8b", "qwen3-vl:8b-instruct"]
WHISPER_MODEL = "medium"
OMNIPARSER_REPO = "microsoft/OmniParser-v2.0"
OMNIPARSER_FILE = "icon_detect_v3/model.pt"
MODELO_DE_VOZ = ROOT / "models" / "onnx" / "model_fp16.onnx"
# De donde sale: es, byte a byte, el que guarda el repositorio con Git LFS.
VOZ_REPO, VOZ_FILE = "onnx-community/Kokoro-82M-v1.0-ONNX", "onnx/model_fp16.onnx"
VOZ_REVISION = "1939ad2a8e416c0acfeecc08a694d14ef25f2231"

# Modulo a importar por cada paquete (nombre pip -> nombre import).
IMPORTS_COMUNES = {
    "numpy": "numpy", "pandas": "pandas", "scikit-learn": "sklearn",
    "joblib": "joblib", "pydantic": "pydantic", "requests": "requests",
    "psutil": "psutil", "watchdog": "watchdog", "pefile": "pefile",
    "matplotlib": "matplotlib", "plotly": "plotly", "Flask": "flask",
    "Flask-SocketIO": "flask_socketio",
    "Pillow": "PIL", "mss": "mss", "opencv-python": "cv2",
    "pyautogui": "pyautogui", "pygetwindow": "pygetwindow", "ollama": "ollama",
    "torch": "torch", "huggingface_hub": "huggingface_hub",
    "onnxruntime": "onnxruntime", "paddleocr": "paddleocr",
    "faster-whisper": "faster_whisper", "ctranslate2": "ctranslate2",
    "av": "av", "sounddevice": "sounddevice", "soundfile": "soundfile",
    "pyttsx3": "pyttsx3", "rapidfuzz": "rapidfuzz",
    "pytest": "pytest", "PySide6": "PySide6",
}
IMPORTS_WINDOWS = {
    "pywin32": "win32con", "comtypes": "comtypes", "pywinauto": "pywinauto",
    "dxcam": "dxcam",
}
IMPORTS_MAC = {
    "pyobjc-framework-Cocoa": "AppKit", "pyobjc-framework-Quartz": "Quartz",
    "pyobjc-framework-ApplicationServices": "ApplicationServices",
    "pyobjc-framework-ScreenCaptureKit": "ScreenCaptureKit",
    "pyobjc-framework-AVFoundation": "AVFoundation",
}

# Lo que main.py importa sin condiciones: sin esto JARVIS no arranca.
OBLIGATORIOS = {"numpy", "Pillow", "psutil", "ollama"}
OBLIGATORIOS_WINDOWS = {"pyautogui", "pygetwindow"}
# Lo que se pierde sin cada uno de los demas.
_OIDO, _VOZ, _VISION = "entender lo que dices", "la voz propia de JARVIS", "reconocer botones por la imagen"
_VENTANAS = "mover ventanas y pulsar botones"
PERDIDA = {
    "faster-whisper": _OIDO, "ctranslate2": _OIDO, "av": _OIDO, "sounddevice": "el microfono",
    "rapidfuzz": "la correccion rapida de nombres mal oidos (hay otra mas lenta)",
    "onnxruntime": _VOZ, "soundfile": _VOZ, "pyttsx3": "la voz de respaldo",
    "torch": _VISION, "huggingface_hub": _VISION, "opencv-python": _VISION, "pydantic": _VISION,
    "paddleocr": "leer los textos de la pantalla", "mss": "la captura de pantalla de respaldo",
    "dxcam": "la captura de pantalla rapida", "pyautogui": "la entrada de respaldo",
    "watchdog": "ver al momento los programas nuevos", "pefile": "leer la version de los programas",
    "pywin32": _VENTANAS, "comtypes": _VENTANAS, "pywinauto": _VENTANAS,
    "pyobjc-framework-Cocoa": _VENTANAS, "pyobjc-framework-Quartz": _VENTANAS,
    "pyobjc-framework-ApplicationServices": _VENTANAS,
    "pyobjc-framework-AVFoundation": "saber si el microfono tiene permiso",
}
SOLO_PRUEBAS = "JARVIS funciona igual, solo lo usan las pruebas o modulos experimentales"

problemas: list[str] = []
avisos: list[str] = []


# ----------------------------------------------------------------- utilidades
def titulo(texto: str) -> None:
    print("\n" + "=" * 64 + f"\n {texto}\n" + "=" * 64, flush=True)


def ejecutar(cmd: list[str], **kw) -> int:
    print("  > " + " ".join(cmd), flush=True)
    try:
        return subprocess.call(cmd, **kw)
    except FileNotFoundError:
        return 127


def pip(*args: str) -> int:
    return ejecutar([sys.executable, "-m", "pip", *args])


def preguntar(texto: str, por_defecto_si: bool) -> bool:
    if por_defecto_si:
        return True
    try:
        return input(f"{texto} [s/N]: ").strip().lower() in ("s", "si", "y", "yes")
    except EOFError:
        return False


def leer_requirements() -> list[str]:
    lineas = []
    for linea in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if linea and not linea.startswith("#"):
            lineas.append(linea)
    return lineas


def aplica_a_este_so(req: str) -> bool:
    if ";" not in req:
        return True
    marcador = req.split(";", 1)[1].replace(" ", "")
    if 'sys_platform=="win32"' in marcador:
        return IS_WINDOWS
    if 'sys_platform=="darwin"' in marcador:
        return IS_MAC
    return True


# ------------------------------------------------------------------- 1. python
def comprobar_python() -> None:
    titulo("[1/8] Sistema y Python")
    print(f"  SO: {platform.system()} {platform.release()} ({platform.machine()})")
    print(f"  Python: {sys.version.split()[0]} en {sys.executable}")
    if sys.version_info < (3, 14):
        print("\nERROR: JARVIS necesita Python 3.14 o superior.")
        if IS_MAC:
            print("Instala uno con:  brew install python@3.14  (https://brew.sh)")
        else:
            print("Descargalo de https://www.python.org/downloads/ (marca 'Add to PATH').")
        sys.exit(1)
    if not (IS_WINDOWS or IS_MAC):
        avisos.append("Sistema no soportado oficialmente (solo Windows y macOS); se intenta igualmente.")


# ---------------------------------------------------------------------- 2. venv
def asegurar_venv(args: argparse.Namespace, argv: list[str]) -> None:
    usar_venv = IS_MAC or args.venv
    en_venv = sys.prefix != sys.base_prefix
    if not usar_venv or en_venv:
        return
    titulo("[2/8] Entorno virtual .venv")
    py = VENV_DIR / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
    if not py.exists():
        import venv
        # Una creacion cortada a medias deja la carpeta sin Python: se rehace entera.
        print(f"  Creando {VENV_DIR} ...")
        venv.EnvBuilder(with_pip=True, clear=VENV_DIR.exists()).create(VENV_DIR)
    print(f"  Continuando la instalacion con {py}")
    sys.exit(subprocess.call([str(py), str(Path(__file__).resolve()), *argv]))


# ---------------------------------------------------------------------- 3. pip
def actualizar_pip() -> None:
    titulo("[3/8] Actualizando pip")
    if pip("install", "--upgrade", "pip", "setuptools", "wheel") != 0:
        problemas.append("No se pudo actualizar pip.")


# --------------------------------------------------------------------- 4. torch
def termina_bien(orden: list[str], segundos: float) -> bool:
    """True si la orden acaba con codigo 0 dentro del plazo: una que se cuelga cuenta como un fallo."""
    try:
        return subprocess.run(orden, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=segundos).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def hay_gpu_nvidia() -> bool:
    return bool(shutil.which("nvidia-smi")) and termina_bien(["nvidia-smi"], 30)


def instalar_torch(args: argparse.Namespace) -> None:
    titulo("[4/8] PyTorch")
    req = next((r for r in leer_requirements() if r.lower().startswith("torch")), "torch")
    if IS_WINDOWS and not args.sin_gpu and hay_gpu_nvidia():
        indice = f"https://download.pytorch.org/whl/{args.cuda}"
        print(f"  GPU NVIDIA detectada: instalando torch con CUDA ({args.cuda})")
        if pip("install", req, "--index-url", indice) == 0:
            return
        avisos.append(f"torch con CUDA {args.cuda} fallo; se instala la version CPU. "
                      "Prueba otro indice con --cuda cu126 o --cuda cu130.")
    elif IS_MAC:
        print("  macOS: torch estandar (usa la GPU de Apple via MPS cuando existe).")
    if pip("install", req) != 0:
        avisos.append("No se pudo instalar torch.")


# ------------------------------------------------------------ 5. requirements
def instalar_requirements() -> None:
    titulo("[5/8] Dependencias de requirements.txt")
    print("  Puede tardar varios minutos...")
    if pip("install", "-r", str(REQUIREMENTS)) == 0:
        return
    print("\n  La instalacion conjunta fallo; reintentando paquete a paquete...")
    for req in leer_requirements():
        if not aplica_a_este_so(req):
            continue
        if pip("install", req) != 0:
            avisos.append(f"No se pudo instalar: {req}")


# ------------------------------------------------------------- 6. verificacion
def verificar_imports() -> None:
    """Un obligatorio que no se importa es un error; de lo demas se dice que se pierde."""
    titulo("[6/8] Comprobando que cada modulo se importa")
    mapa = {**IMPORTS_COMUNES, **(IMPORTS_WINDOWS if IS_WINDOWS else {}), **(IMPORTS_MAC if IS_MAC else {})}
    obligatorios = OBLIGATORIOS | (OBLIGATORIOS_WINDOWS if IS_WINDOWS else set())
    for paquete, modulo in mapa.items():
        try:
            r = subprocess.run([sys.executable, "-c", f"import {modulo}"],
                               capture_output=True, text=True, errors="replace", timeout=300)
            bien, ultima = r.returncode == 0, (r.stderr.strip().splitlines() or ["?"])[-1]
        except subprocess.TimeoutExpired:
            bien, ultima = False, "no termina de cargarse"
        if bien:
            print(f"  OK    {paquete}")
        else:
            print(f"  FALLO {paquete} ({modulo}): {ultima}")
            if paquete in obligatorios:
                problemas.append(f"Falta {paquete}, imprescindible para arrancar JARVIS -> {ultima}")
            else:
                perdida = f"te quedas sin {PERDIDA[paquete]}" if paquete in PERDIDA else SOLO_PRUEBAS
                avisos.append(f"Falta {paquete}: {perdida} -> {ultima}")


# ------------------------------------------------------------------ 7. ollama
def ollama_responde() -> bool:
    return termina_bien(["ollama", "list"], 30)


def instalar_ollama(args: argparse.Namespace) -> bool:
    if shutil.which("ollama"):
        return True
    print("  Ollama no esta instalado.")
    if not preguntar("  Instalar Ollama ahora?", args.si):
        avisos.append("Ollama no instalado: descargalo de https://ollama.com/download")
        return False
    if IS_WINDOWS and shutil.which("winget"):
        # Ya se ha dicho que si a instalarlo: sin esto, winget se queda esperando a que se acepten sus condiciones.
        ejecutar(["winget", "install", "-e", "--id", "Ollama.Ollama", "--source", "winget", "--silent",
                  "--accept-package-agreements", "--accept-source-agreements"])
    elif IS_MAC and shutil.which("brew"):
        ejecutar(["brew", "install", "--cask", "ollama"])
    else:
        avisos.append("Instala Ollama a mano desde https://ollama.com/download y vuelve a ejecutar.")
        return False
    if shutil.which("ollama"):
        return True
    # En Windows el PATH nuevo no se ve hasta abrir otra consola.
    candidato = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama/ollama.exe"
    if IS_WINDOWS and candidato.exists():
        os.environ["PATH"] = str(candidato.parent) + os.pathsep + os.environ["PATH"]
        return True
    avisos.append("Ollama instalado pero no aparece en el PATH: cierra y vuelve a abrir la consola.")
    return False


def arrancar_ollama() -> bool:
    if ollama_responde():
        return True
    print("  Arrancando el servidor de Ollama...")
    if IS_MAC and Path("/Applications/Ollama.app").exists():
        subprocess.call(["open", "-a", "Ollama"])
    else:
        flags = 0x00000008 if IS_WINDOWS else 0  # DETACHED_PROCESS
        subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=flags,
                         start_new_session=not IS_WINDOWS)
    for _ in range(30):
        time.sleep(1)
        if ollama_responde():
            return True
    return False


def preparar_ollama(args: argparse.Namespace) -> None:
    titulo("[7/8] Ollama y modelos de lenguaje/vision")
    if not instalar_ollama(args):
        problemas.append("Ollama no disponible: Brain y Vision no funcionaran.")
        return
    if not arrancar_ollama():
        problemas.append("El servidor de Ollama no responde; abre la aplicacion Ollama y repite.")
        return
    for modelo in OLLAMA_MODELS:
        if ejecutar(["ollama", "pull", modelo]) != 0:
            problemas.append(f"No se pudo descargar el modelo Ollama {modelo}.")


# ------------------------------------------------------------ 8. otros modelos
def _problema_del_modelo_de_voz() -> str | None:
    """El modelo de voz viaja por Git LFS: sin el, el clon solo trae un puntero de 134 bytes."""
    sys.path.insert(0, str(ROOT))
    from src.core.startup_check import voice_model_problem

    return voice_model_problem(MODELO_DE_VOZ)


def comprobar_modelo_de_voz() -> None:
    problema = _problema_del_modelo_de_voz()
    if problema:
        avisos.append(f"Te quedas sin {_VOZ}: {problema}")


def descargar_modelo_de_voz() -> None:
    """Pone el modelo donde solo esta el puntero, sin necesitar Git LFS."""
    if _problema_del_modelo_de_voz() is None:
        return
    codigo = (
        "import shutil; from huggingface_hub import hf_hub_download;"
        f"shutil.copyfile(hf_hub_download(repo_id='{VOZ_REPO}', filename='{VOZ_FILE}', revision='{VOZ_REVISION}'),"
        f" {str(MODELO_DE_VOZ)!r}); print('  Voz lista')"
    )
    if ejecutar([sys.executable, "-c", codigo]) == 0:
        # Para git tiene que seguir igual: como cambio sin guardar, lo apartaria al bajar otra version de JARVIS.
        ejecutar(["git", "-C", str(ROOT), "update-index", "--skip-worktree", str(MODELO_DE_VOZ)])


def precargar_modelos() -> None:
    titulo("[8/8] Modelos locales (Whisper, OmniParser y la voz)")
    codigo_whisper = (
        "from faster_whisper import WhisperModel;"
        f"WhisperModel('{WHISPER_MODEL}', device='cpu', compute_type='int8');"
        "print('  Whisper listo')"
    )
    if ejecutar([sys.executable, "-c", codigo_whisper]) != 0:
        avisos.append(f"Whisper '{WHISPER_MODEL}' no se descargo; se intentara en el primer uso.")
    codigo_omni = (
        "from huggingface_hub import hf_hub_download;"
        f"print('  OmniParser:', hf_hub_download(repo_id='{OMNIPARSER_REPO}', filename='{OMNIPARSER_FILE}'))"
    )
    if ejecutar([sys.executable, "-c", codigo_omni]) != 0:
        avisos.append("Pesos de OmniParser no descargados; se intentara en el primer uso.")
    descargar_modelo_de_voz()


# ------------------------------------------------------------ permisos macOS
def permisos_mac() -> None:
    if not IS_MAC:
        return
    titulo("Permisos de macOS (hazlo una vez)")
    print("  Ajustes del Sistema > Privacidad y seguridad. Concede a la aplicacion")
    print("  desde la que ejecutas JARVIS (Terminal, iTerm o VS Code):")
    print("    - Accesibilidad          (mover ventanas, raton y teclado)")
    print("    - Grabacion de pantalla  (capturas para vision/calibracion)")
    print("    - Microfono              (voz)")
    print("    - Automatizacion         (si se piden permisos de control de apps)")
    print("  Despues cierra y vuelve a abrir esa aplicacion.")


# ---------------------------------------------------------------------- main
def main() -> None:
    argv = sys.argv[1:]
    p = argparse.ArgumentParser(description="Instalador de JARVIS (Windows/macOS)")
    p.add_argument("--si", action="store_true")
    p.add_argument("--sin-modelos", action="store_true")
    p.add_argument("--sin-gpu", action="store_true")
    p.add_argument("--venv", action="store_true")
    p.add_argument("--cuda", default="cu128")
    args = p.parse_args(argv)

    os.chdir(ROOT)
    comprobar_python()
    asegurar_venv(args, argv)
    actualizar_pip()
    instalar_torch(args)
    instalar_requirements()
    verificar_imports()
    if args.sin_modelos:
        print("\n  --sin-modelos: se omiten Ollama y la descarga de modelos.")
    else:
        preparar_ollama(args)
        precargar_modelos()
    comprobar_modelo_de_voz()
    permisos_mac()

    titulo("RESUMEN")
    for a in avisos:
        print(f"  AVISO: {a}")
    for e in problemas:
        print(f"  ERROR: {e}")
    en_venv = sys.prefix != sys.base_prefix
    lanzar = (f"{VENV_DIR / ('Scripts/python.exe' if IS_WINDOWS else 'bin/python')} main.py"
              if en_venv else "python main.py")
    if problemas:
        print("\n  Instalacion terminada CON ERRORES (ver arriba): arreglalos y vuelve a lanzar el instalador.")
        sys.exit(1)
    print("\n  INSTALACION COMPLETADA.")
    print(f"  Para arrancar JARVIS desde {ROOT}:\n    {lanzar}")


if __name__ == "__main__":
    main()
