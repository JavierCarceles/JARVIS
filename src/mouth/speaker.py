"""
Sintesis de voz usando motor Kokoro ONNX.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
from typing import Dict, List, Optional

import numpy as np
import onnxruntime as rt
import soundfile as sf
import sys as _sys

from src.desktop.native_imports import lazy_module as _lazy_module

if _sys.platform == "win32":
    import winsound
else:
    winsound = _lazy_module("winsound", required_platform="win32")

try:
    import pyttsx3
    _PYTTSX3_AVAILABLE = True
except Exception:
    _PYTTSX3_AVAILABLE = False

from src.core.config import (
    get_project_root,
    get_timeout_config,
    get_voice_config,
    save_voice_preference,
)
from src.core.log import get_logger
from src.mouth.spelling import spanish_sounds, spell_numbers

logger = get_logger(__name__)

SAMPLE_RATE = 24000
# Margen sobre la duracion del audio antes de dar por colgado al reproductor externo.
_PLAYBACK_MARGIN_SECONDS = 15.0
# Kokoro admite 510 fonemas por sintesis (en espanol, uno por letra mas o menos) y corta el resto.
_MAX_SPOKEN_CHARS = 350
_SENTENCE_ENDS = (". ", "? ", "! ", "; ", ": ")


def _play_wav(path: str, seconds: float) -> None:
    """Reproduce un WAV y espera a que termine, con lo que trae cada sistema."""
    if _sys.platform == "win32":
        winsound.PlaySound(path, winsound.SND_FILENAME)
        return
    # afplay viene con macOS; aplay, con ALSA en Linux.
    player = "afplay" if _sys.platform == "darwin" else "aplay"
    subprocess.run([player, path], check=True, capture_output=True, timeout=seconds + _PLAYBACK_MARGIN_SECONDS)


def split_for_speech(text: str, limit: int = _MAX_SPOKEN_CHARS) -> List[str]:
    """Trozos que caben en una sintesis: por frases y, si una sola no cabe, por palabras."""
    rest = " ".join(text.split())
    pieces = []
    while len(rest) > limit:
        window = rest[: limit + 1]
        cut = max(window.rfind(mark) for mark in _SENTENCE_ENDS) + 1
        if cut <= 0:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = limit
        pieces.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    return [*pieces, rest] if rest else pieces


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError as exc:
        logger.debug("No se pudo borrar el audio temporal %s: %s", path, exc)


class Mouth:
    """
    Controla la sintesis de voz utilizando el motor Kokoro ONNX.
    """

    GROUP_VOICE_IDS = {
        "af",
        "am",
        "bf",
        "bm",
    }

    def __init__(self):
        """
        Inicializa el motor de sintesis de voz.
        """

        config = get_voice_config()
        timeout_config = get_timeout_config()

        self.PROJECT_ROOT = get_project_root()

        self.MODEL_DIR = self.PROJECT_ROOT / config.model_dir

        self.ONNX_MODEL_PATH = self.MODEL_DIR / "onnx" / config.onnx_model_file

        self.STYLE_VECTOR_FILE = self.PROJECT_ROOT / config.voice_styles_dir

        self.TOKEN_MAP_FILE = self.PROJECT_ROOT / config.config_file

        self.tokenizer_path = self.PROJECT_ROOT / config.tokenizer_file

        self.session = None

        self.pyttsx3_engine = None

        self.tts_engine = "onnx"

        self.style_vector: Optional[np.ndarray] = None

        self.token_map = None

        self.current_voice_id = str(config.default_voice_id).strip()

        self._voice_cache: Dict[
            str,
            np.ndarray,
        ] = {}

        self._initialize_session()
        self._load_parameters()

    # ========================================================================
    # INICIALIZACION
    # ========================================================================

    def _initialize_session(self):
        """Inicializa la sesion ONNX, con fallback a pyttsx3 si falla."""

        try:
            self.session = rt.InferenceSession(str(self.ONNX_MODEL_PATH))
            self.tts_engine = "onnx"
            logger.info("[VOICE] Sesion ONNX inicializada correctamente: " + str(self.ONNX_MODEL_PATH))

        except FileNotFoundError as e:
            logger.error("[VOICE] No se encontro el modelo ONNX: " + str(self.ONNX_MODEL_PATH) + " (" + str(e) + ")")
            self.session = None
            self._init_pyttsx3_fallback()

        except Exception as e:
            logger.error("[VOICE] Error inicializando sesion ONNX: " + str(e))
            self.session = None
            self._init_pyttsx3_fallback()

    def _init_pyttsx3_fallback(self):
        """Inicializa pyttsx3 como motor TTS de respaldo cuando ONNX no esta disponible."""
        if not _PYTTSX3_AVAILABLE:
            logger.error("[VOICE] pyttsx3 no esta instalado. No hay motor TTS disponible.")
            self.tts_engine = None
            return
        try:
            self.pyttsx3_engine = pyttsx3.init()
            self.tts_engine = "pyttsx3"
            logger.info("[VOICE] Motor pyttsx3 inicializado como respaldo.")
        except Exception as e:
            logger.error("[VOICE] No se pudo inicializar pyttsx3: " + str(e))
            self.pyttsx3_engine = None
            self.tts_engine = None

    def _load_parameters(self):
        """Carga los parametros necesarios del motor."""

        if self.session is None and self.tts_engine != "pyttsx3":
            logger.error("[!] ADVERTENCIA: No se pudo iniciar el motor. Revisa las rutas.")
            return

        self.token_map = self._load_token_map()

        if self.token_map is None:
            logger.warning("[VOICE] No se pudo cargar el mapa de tokens.")
            return

        available_voices = self.get_available_voices()

        if not available_voices:
            return

        requested_voice = self.current_voice_id

        if requested_voice not in available_voices:
            logger.warning(
                "[VOICE] La voz configurada '%s' no existe en %s",
                requested_voice,
                self.STYLE_VECTOR_FILE,
            )

            if "am_eric" in available_voices:
                requested_voice = "am_eric"

            else:
                requested_voice = available_voices[0]

        if self._load_voice(
            requested_voice,
            persist=False,
        ):
            pass

        else:
            logger.error("[VOICE] No se pudo cargar ninguna voz")

    # ========================================================================
    # VOCES
    # ========================================================================

    def get_available_voices(self) -> List[str]:
        """
        Devuelve los IDs de voz disponibles en models/voices.

        Los archivos de grupo af.bin, am.bin, bf.bin y bm.bin no son
        considerados voces individuales.
        """

        try:
            if not self.STYLE_VECTOR_FILE.exists():
                logger.warning(
                    "[VOICE] No existe el directorio de voces: %s",
                    self.STYLE_VECTOR_FILE,
                )
                return []

            voices: List[str] = []

            for path in self.STYLE_VECTOR_FILE.glob("*.bin"):
                voice_id = path.stem.strip()

                if not voice_id:
                    continue

                if voice_id.casefold() in (self.GROUP_VOICE_IDS):
                    continue

                voices.append(voice_id)

            voices.sort(key=str.casefold)

            return voices

        except Exception as exc:
            logger.info("Error obteniendo voces disponibles: " + str(exc))
            return []

    def has_voice(
        self,
        voice_id: str,
    ) -> bool:
        """
        Comprueba si existe una voz concreta.
        """

        if not voice_id:
            return False

        voice_id = str(voice_id).strip()

        if not voice_id:
            return False

        if voice_id.casefold() in (self.GROUP_VOICE_IDS):
            return False

        voice_path = self.STYLE_VECTOR_FILE / f"{voice_id}.bin"

        return voice_path.is_file()

    def _load_voice_style_vector(
        self,
        voice_id: str,
    ) -> np.ndarray:
        """
        Carga el vector de estilo correspondiente a voice_id.
        """

        normalized_voice_id = str(voice_id).strip()

        if not normalized_voice_id:
            raise ValueError("El ID de voz esta vacio")

        if normalized_voice_id.casefold() in (self.GROUP_VOICE_IDS):
            raise ValueError(
                f"'{normalized_voice_id}' "
                "es un archivo de grupo y no "
                "una voz seleccionable"
            )

        if normalized_voice_id in (self._voice_cache):
            return self._voice_cache[normalized_voice_id]

        voice_path = self.STYLE_VECTOR_FILE / f"{normalized_voice_id}.bin"

        if not voice_path.is_file():
            raise FileNotFoundError(f"No existe la voz: {voice_path}")

        voice_np = np.fromfile(
            str(voice_path),
            dtype=np.float32,
        )

        if voice_np.size == 0:
            raise ValueError(f"La voz esta vacia: {voice_path}")

        if voice_np.size % 256 != 0:
            raise ValueError(
                f"El vector de voz no tiene un tamano compatible con 256: {voice_path}"
            )

        style_vector = voice_np.reshape(
            -1,
            1,
            256,
        )

        self._voice_cache[normalized_voice_id] = style_vector

        logger.info(f"Voice style loaded: {voice_id} | path={voice_path} | shape={style_vector.shape}")

        return style_vector

    def _load_voice(
        self,
        voice_id: str,
        persist: bool = False,
    ) -> bool:
        """
        Carga una voz y la establece como voz actual.
        """

        try:
            style_vector = self._load_voice_style_vector(voice_id)

            self.style_vector = style_vector

            self.current_voice_id = str(voice_id).strip()

            if persist:
                saved = save_voice_preference(self.current_voice_id)

                if not saved:
                    logger.warning(
                        "[VOICE] "
                        "La voz se cambio correctamente, "
                        "pero no se pudo guardar la preferencia: %s",
                        self.current_voice_id,
                    )

            return True

        except Exception as exc:
            logger.debug("Mouth._load_voice: %s", exc)
            return False

    def set_voice(
        self,
        voice_id: str,
    ) -> bool:
        """
        Cambia la voz actualmente utilizada.

        El cambio se realiza en caliente y no requiere
        reiniciar Jarvis.
        """

        normalized_voice_id = str(voice_id).strip()

        if not normalized_voice_id:
            logger.warning("[VOICE] ID de voz vacio")
            return False

        if not self.has_voice(normalized_voice_id):
            logger.warning(
                "[VOICE] La voz '%s' no existe en %s",
                normalized_voice_id,
                self.STYLE_VECTOR_FILE,
            )
            return False

        if not self._load_voice(
            normalized_voice_id,
            persist=True,
        ):
            return False

        logger.info("Voz configurada: " + normalized_voice_id)

        return True

    def get_current_voice(self) -> str:
        """Devuelve el ID de la voz actualmente activa."""
        return self.current_voice_id

    # ========================================================================
    # TOKENIZACION
    # ========================================================================

    def _load_token_map(
        self,
    ) -> Optional[dict]:
        """
        Carga el mapa de tokens.
        """

        try:
            with open(
                self.TOKEN_MAP_FILE,
                "r",
                encoding="utf-8",
            ) as f:
                logger.debug(
                    "[VOICE] Mapa de tokens cargado de: %s",
                    self.TOKEN_MAP_FILE,
                )

                return json.load(f)

        except Exception as e:
            logger.debug("Mouth._load_token_map: %s", e)
            return None

    def _text_to_tokens(
        self,
        text: str,
        voice_id: str,
    ) -> Optional[np.ndarray]:
        """
        Convierte texto a tokens para el modelo.
        """

        logger.debug(
            "[DEBUG TTS] Texto original recibido: '%s'",
            text,
        )

        if not text or text.strip() == "":
            logger.debug("[DEBUG TTS] El texto esta vacio")
            return None

        if not self.tokenizer_path or not self.tokenizer_path.exists():
            return None

        try:
            with open(
                self.tokenizer_path,
                "r",
                encoding="utf-8",
            ) as f:
                tokenizer_data = json.load(f)

            vocab = tokenizer_data.get(
                "model",
                {},
            ).get(
                "vocab",
                {},
            )

            pad_id = vocab.get(
                "$",
                0,
            )

            words = spanish_sounds(text).split()

            phoneme_words = []

            for word in words:
                match = re.search(
                    r"[a-z\u0261\u0272\u0279\u02a7]",
                    word,
                )

                if match:
                    idx = match.start()

                    word = word[:idx] + "\u02c8" + word[idx:]

                phoneme_words.append(word)

            text_phonemes = " ".join(phoneme_words)

            token_ids = [pad_id]

            for char in text_phonemes:
                if char in vocab:
                    token_ids.append(vocab[char])

            token_ids.append(pad_id)

            if len(token_ids) <= 2:
                logger.debug("[DEBUG TTS] No se genero ningun token valido.")
                return None

            return np.array(
                [token_ids],
                dtype=np.int64,
            )

        except Exception as e:
            logger.debug("Mouth._text_to_tokens: %s", e)
            return None

    # ========================================================================
    # SINTESIS
    # ========================================================================

    def speak(
        self,
        text: str,
        voice_id: Optional[str] = None,
        output_file: str = "output.wav",
    ) -> Optional[str]:
        """
        Convierte texto a voz y lo reproduce.

        Si voice_id es None se utiliza la voz actualmente seleccionada.
        """

        if self.tts_engine is None:
            logger.error(r"[ERROR] Motor no cargado. Imposible hablar.")
            return None

        if not text or not text.strip():
            logger.debug(r"[DEBUG] Texto vacio, no generando audio.")
            return None

        # Si ONNX no esta disponible, usar pyttsx3
        if self.tts_engine == "pyttsx3" and self.pyttsx3_engine is not None:
            return self._speak_pyttsx3(text, voice_id)

        selected_voice = str(voice_id).strip() if voice_id else self.current_voice_id

        if not selected_voice:
            logger.error(r"[VOICE] No hay una voz seleccionada.")
            return None

        if selected_voice != self.current_voice_id:
            if not self.set_voice(selected_voice):
                return None

        if self.style_vector is None:
            logger.error("[VOICE] No hay vector de estilo cargado.")
            return None

        spoken = None
        for piece in split_for_speech(spell_numbers(text)):
            spoken = self._synthesize_onnx(piece, selected_voice)
            if spoken is None:
                return None
        return spoken

    def _synthesize_onnx(self, text: str, selected_voice: str) -> Optional[str]:
        """Sintetiza con Kokoro un trozo que cabe entero y lo reproduce."""
        tokens_input = self._text_to_tokens(
            text,
            selected_voice,
        )

        if tokens_input is None:
            logger.warning("[FALLO] No se pueden generar tokens.")
            return None

        try:
            num_tokens = tokens_input.shape[1] - 2

            max_style_index = self.style_vector.shape[0] - 1

            max_tokens = min(
                510,
                max_style_index,
            )

            if num_tokens > max_tokens:
                logger.warning(r"[ADVERTENCIA] El texto es demasiado largo. Kokoro lo truncara.")

                num_tokens = max_tokens

                pad_id = tokens_input[0][-1]

                token_ids = list(tokens_input[0][: num_tokens + 1])

                if not token_ids or token_ids[-1] != pad_id:
                    token_ids.append(pad_id)

                tokens_input = np.array(
                    [token_ids],
                    dtype=np.int64,
                )

            num_tokens = min(
                num_tokens,
                max_style_index,
            )

            ref_s = self.style_vector[num_tokens]

            audio = self.session.run(
                None,
                {
                    "input_ids": tokens_input,
                    "style": ref_s,
                    "speed": np.ones(
                        1,
                        dtype=np.float32,
                    ),
                },
            )[0]

            temp_file = tempfile.NamedTemporaryFile(
                suffix=".wav",
                delete=False,
            )

            temp_path = temp_file.name
            temp_file.close()

            try:
                sf.write(
                    temp_path,
                    audio[0],
                    SAMPLE_RATE,
                )

                logger.debug(
                    "[+] Audio temporal generado: %s | voz=%s",
                    temp_path,
                    selected_voice,
                )

                _play_wav(temp_path, len(audio[0]) / SAMPLE_RATE)

                logger.debug(r"[+] Audio reproducido")
            finally:
                # Tambien si la reproduccion falla: el WAV no se queda en la carpeta temporal.
                _remove_quietly(temp_path)

            return temp_path

        except Exception as e:
            logger.error(f"[VOICE] Error en _synthesize_onnx: {e}")
            return None

    def _speak_pyttsx3(
        self,
        text: str,
        voice_id: Optional[str] = None,
    ) -> Optional[str]:
        """
        Sintetiza y reproduce texto usando pyttsx3 (fallback de Windows SAPI).
        """
        try:
            selected_voice = str(voice_id).strip() if voice_id else self.current_voice_id

            if selected_voice:
                voices = self.pyttsx3_engine.getProperty("voices")
                for v in voices:
                    if selected_voice.lower() in v.id.lower() or selected_voice.lower() in v.name.lower():
                        self.pyttsx3_engine.setProperty("voice", v.id)
                        break

            self.pyttsx3_engine.say(text)
            self.pyttsx3_engine.runAndWait()
            return text

        except Exception as e:
            logger.error(f"[VOICE] Error en _speak_pyttsx3: {e}")
            return None

    def speak_async(
        self,
        text: str,
        voice_id: Optional[str] = None,
        output_file: str = "output.wav",
    ):
        """
        Version async de speak que no bloquea.
        """

        def _speak():
            self.speak(
                text,
                voice_id,
                output_file,
            )

        thread = threading.Thread(
            target=_speak,
            daemon=True,
        )

        thread.start()

        return thread
