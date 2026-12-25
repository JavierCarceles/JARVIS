# -*- coding: utf-8 -*-
"""Tests de listener.py (Ear, nodos de audio, calibracion, deteccion, grabacion, transcripcion)."""

from unittest.mock import MagicMock, patch, call

import pytest

from src.ear.listener import (
    AudioCapabilities,
    AudioNode,
    CalibrationNode,
    DetectionNode,
    RecordingNode,
    TranscriptionNode,
    Ear,
)


@pytest.fixture(autouse=True)
def _sin_modelo_ni_microfono(monkeypatch):
    """Whisper no se descarga ni se carga, y sounddevice es un doble: el instalador lo da por opcional."""
    monkeypatch.setattr("src.ear.listener.WhisperModel", MagicMock())
    monkeypatch.setattr("src.ear.listener.sd", MagicMock())


class TestAudioCapabilities:
    def test_defaults(self):
        caps = AudioCapabilities()
        assert caps.sample_rate == 16000
        assert caps.channels == 1
        assert caps.dtype == "float32"
        assert caps.block_duration == 0.03
        assert caps.max_recording_time == 10.0
        assert caps.silence_threshold == 0.8
        assert caps.sensitivity_multiplier == 3.0

    def test_custom_values(self):
        caps = AudioCapabilities(
            sample_rate=44100, channels=2, dtype="int16",
            block_duration=0.1, max_recording_time=30.0,
            silence_threshold=1.0, sensitivity_multiplier=5.0,
        )
        assert caps.sample_rate == 44100
        assert caps.channels == 2
        assert caps.dtype == "int16"
        assert caps.block_duration == 0.1
        assert caps.max_recording_time == 30.0
        assert caps.silence_threshold == 1.0
        assert caps.sensitivity_multiplier == 5.0


class TestAudioNode:
    def test_init(self):
        node = AudioNode("test_node")
        assert node.name == "test_node"
        assert node.capabilities is not None
        assert isinstance(node.capabilities, AudioCapabilities)

    def test_execute(self):
        node = AudioNode("test_node")
        import numpy as np
        audio = np.array([1.0, 2.0, 3.0])
        result = node.execute(audio)
        assert result["node"] == "test_node"
        assert result["success"] is True
        assert "data" in result

    def test_get_preconditions(self):
        node = AudioNode("test")
        assert node.get_preconditions() == ["audio_available"]

    def test_get_effects(self):
        node = AudioNode("test")
        assert node.get_effects() == ["audio_processed"]

    def test_get_cost(self):
        node = AudioNode("test")
        assert node.get_cost() == 1.0


class TestCalibrationNode:
    def test_init(self):
        node = CalibrationNode("calib")
        assert node.name == "calib"

    def test_execute_with_audio(self):
        import numpy as np
        node = CalibrationNode("calib")
        chunks = [np.array([0.1, 0.2, 0.3]), np.array([0.4, 0.5, 0.6])]

        result = node.execute(_ColaDeAudio(chunks))
        assert result["success"] is True
        assert "threshold" in result
        assert "noise_level" in result

    def test_execute_empty_queue(self):
        node = CalibrationNode("calib")
        result = node.execute(_ColaDeAudio([]))
        assert result["success"] is True
        assert "threshold" in result

    def test_rms_empty(self):
        import numpy as np
        node = CalibrationNode("calib")
        assert node._rms(np.array([])) == 0.0

    def test_rms_non_empty(self):
        import numpy as np
        node = CalibrationNode("calib")
        audio = np.array([3.0, 4.0])
        result = node._rms(audio)
        assert result == 3.5355339059327378  # sqrt((9+16)/2) = sqrt(12.5)


class TestDetectionNode:
    def test_init(self):
        node = DetectionNode("detection")
        assert node.name == "detection"

    @patch("src.ear.listener.time")
    def test_execute_detects_speech(self, mock_time):
        import numpy as np
        mock_time.time = MagicMock(return_value=0.0)
        mock_time.sleep = MagicMock()

        node = DetectionNode("detection")
        audio_queue = MagicMock()
        chunk = np.array([10.0, 20.0])
        audio_queue.empty = MagicMock(side_effect=[False, True])
        audio_queue.get = MagicMock(return_value=MagicMock(flatten=MagicMock(return_value=chunk)))

        result = node.execute(audio_queue, threshold=1.0)
        assert result["success"] is True
        assert result["speech_detected"] is True

    @patch("src.ear.listener.time")
    def test_execute_timeout(self, mock_time):
        mock_time.time = MagicMock(side_effect=[0, 31])  # > 30s timeout
        mock_time.sleep = MagicMock()

        node = DetectionNode("detection")
        audio_queue = MagicMock()
        audio_queue.empty = MagicMock(return_value=True)

        result = node.execute(audio_queue, threshold=1.0)
        assert result["success"] is False
        assert result["speech_detected"] is False


class TestRecordingNode:
    def test_init(self):
        node = RecordingNode("recording")
        assert node.name == "recording"

    @patch("src.ear.listener.time")
    def test_execute_records_audio(self, mock_time):
        import numpy as np
        mock_time.time = MagicMock(return_value=0.0)
        mock_time.sleep = MagicMock()

        node = RecordingNode("recording")
        # Set a very small max recording time so timeout triggers quickly
        node.capabilities.max_recording_time = 0.03  # One block duration
        
        audio_queue = MagicMock()
        chunk = np.array([1.0, 2.0, 3.0])
        # First iteration: audio > threshold, then silence threshold reached
        # Third call to empty() returns True, recording_time reaches max, breaks
        audio_queue.empty = MagicMock(side_effect=[False, False, True])
        audio_queue.get = MagicMock(side_effect=[
            MagicMock(flatten=MagicMock(return_value=chunk)),
            MagicMock(flatten=MagicMock(return_value=chunk)),
        ])
        node.capabilities.silence_threshold = 0.5
        # Override RMS to be above threshold first time, below second
        original_rms = node._rms

        calls = [False]
        def mock_rms(audio):
            if not calls[0]:
                calls[0] = True
                return 5.0  # above threshold
            return 0.0  # below threshold -> silence accumulates
        node._rms = mock_rms

        result = node.execute(audio_queue, threshold=1.0)
        assert result["success"] is True
        assert "audio" in result
        assert "duration" in result
        assert "chunks_count" in result
        assert result["chunks_count"] >= 1


class TestTranscriptionNode:
    @patch("src.ear.listener.WhisperModel", side_effect=RuntimeError("no model"))
    def test_init(self, _mock_model):
        node = TranscriptionNode("transcription")
        assert node.name == "transcription"
        assert node.model_size == "medium"
        assert node.language == "es"
        assert node.model is None

    @patch("src.ear.listener.WhisperModel", side_effect=RuntimeError("no model"))
    def test_execute_sin_modelo_informa_fallo(self, _mock_model):
        # Sin modelo Whisper no se inventa texto: se devuelve un fallo explicito.
        import numpy as np
        node = TranscriptionNode("transcription")
        result = node.execute(np.array([0.1, 0.2]))
        assert result["success"] is False
        assert result["text"] == ""
        assert result["confidence"] == 0.0
        assert "Whisper" in result["error"]

    def test_load_model_fallback(self):
        with patch("src.ear.listener.WhisperModel", side_effect=RuntimeError("fail")):
            node = TranscriptionNode("transcription")
            node._load_model()
            assert node.model is None


class TestEar:
    def test_init(self):
        ear = Ear()
        assert ear.model_size == "medium"
        assert ear.language == "es"
        assert ear.calibration_node is not None
        assert ear.detection_node is not None
        assert ear.recording_node is not None
        assert ear.transcription_node is not None

    def test_init_custom_params(self):
        ear = Ear(model_size="small", language="en")
        assert ear.model_size == "small"
        assert ear.language == "en"

    def test_get_audio_pipeline(self):
        ear = Ear()
        pipeline = ear.get_audio_pipeline()
        assert len(pipeline) == 4
        assert ear.calibration_node in pipeline
        assert ear.detection_node in pipeline
        assert ear.recording_node in pipeline
        assert ear.transcription_node in pipeline

    def test_get_pipeline_cost(self):
        ear = Ear()
        cost = ear.get_pipeline_cost()
        assert cost >= 0.0

    def test_get_pipeline_preconditions(self):
        ear = Ear()
        pre = ear.get_pipeline_preconditions()
        assert "audio_available" in pre

    def test_get_pipeline_effects(self):
        ear = Ear()
        effects = ear.get_pipeline_effects()
        assert "audio_processed" in effects

    def test_check_activation_word_jarvis(self):
        ear = Ear()
        assert ear._check_activation_word("hola jarvis") is True

    def test_check_activation_word_variant(self):
        ear = Ear()
        assert ear._check_activation_word("jarves abre chrome") is True
        assert ear._check_activation_word("garbez") is True

    def test_check_activation_word_none(self):
        ear = Ear()
        assert ear._check_activation_word("hola amigo") is False

    def test_check_activation_word_empty(self):
        ear = Ear()
        assert ear._check_activation_word("") is False

    def test_get_audio_status(self):
        ear = Ear()
        status = ear.get_audio_status()
        assert "model_size" in status
        assert "language" in status
        assert "pipeline_cost" in status
        assert "pipeline_preconditions" in status
        assert "pipeline_effects" in status
        assert "nodes" in status
        assert len(status["nodes"]) == 4

    def test_listen_returns_none_on_exception(self):
        ear = Ear()
        # El microfono se da por disponible: el test no depende del equipo.
        with patch.object(ear, "check_audio_input", return_value={"available": True}), \
                patch("src.ear.listener.sd.InputStream", side_effect=RuntimeError("fail")):
            result = ear.listen()
            assert result is None

    def test_listen_sin_microfono_no_abre_el_flujo(self):
        ear = Ear()
        with patch.object(ear, "check_audio_input", return_value={"available": False}), \
                patch("src.ear.listener.sd.InputStream") as flujo:
            assert ear.listen() is None
        flujo.assert_not_called()

    @patch("src.ear.listener.sd.InputStream")
    def test_listen_success(self, mock_input_stream):
        mock_ctx = MagicMock()
        mock_input_stream.return_value.__enter__ = MagicMock(return_value=mock_ctx)
        mock_input_stream.return_value.__exit__ = MagicMock(return_value=False)

        ear = Ear()
        ear.calibration_node = MagicMock()
        ear.calibration_node.capabilities.sample_rate = 16000
        ear.calibration_node.capabilities.channels = 1
        ear.calibration_node.capabilities.dtype = "float32"
        ear.calibration_node.capabilities.block_duration = 0.03
        ear.calibration_node.execute = MagicMock(return_value={"success": True, "threshold": 1.0})
        ear.detection_node.execute = MagicMock(return_value={"success": True, "speech_detected": True, "chunk": MagicMock()})
        ear.recording_node.execute = MagicMock(return_value={"success": True, "audio": MagicMock()})
        ear.transcription_node.execute = MagicMock(return_value={"success": True, "text": "hola jarvis"})

        with patch.object(ear, "check_audio_input", return_value={"available": True}):
            result = ear.listen()
        assert result == "hola jarvis"

    def test_process_audio_batch_success(self):
        ear = Ear()
        import numpy as np
        chunk = np.array([0.1, 0.2])
        with patch.object(ear.transcription_node, "execute", return_value={"success": True, "text": "hello"}):
            result = ear.process_audio_batch([chunk])
            assert result == "hello"

    def test_process_audio_batch_failure(self):
        ear = Ear()
        import numpy as np
        chunk = np.array([0.1, 0.2])
        with patch.object(ear.transcription_node, "execute", return_value={"success": False, "error": "fail"}):
            result = ear.process_audio_batch([chunk])
            assert result is None

    def test_process_audio_batch_exception(self):
        ear = Ear()
        with patch.object(ear.transcription_node, "execute", side_effect=RuntimeError("fail")):
            result = ear.process_audio_batch([1, 2, 3])
            assert result is None


class _ColaDeAudio:
    """Cola que entrega un bloque cada ``cadencia`` sondeos, como un microfono de verdad."""

    def __init__(self, bloques, cadencia: int = 4) -> None:
        self.bloques = list(bloques)
        self.cadencia = cadencia
        self.sondeos = 0

    def empty(self) -> bool:
        self.sondeos += 1
        return self.sondeos % self.cadencia != 0 or not self.bloques

    def get(self, timeout=None):
        import queue

        if not self.bloques:
            raise queue.Empty
        return self.bloques.pop(0)


class _Reloj:
    """Tiempo que solo avanza al dormir."""

    def __init__(self) -> None:
        self.ahora = 0.0

    def time(self) -> float:
        return self.ahora

    def sleep(self, segundos: float) -> None:
        self.ahora += segundos


class TestGrabacionConReloj:
    """El limite de grabacion se mide en tiempo real, no en sondeos de la cola."""

    def _nodo(self, monkeypatch):
        import src.ear.listener as listener

        reloj = _Reloj()
        monkeypatch.setattr(listener, "time", reloj)
        return RecordingNode("recording"), reloj

    def test_una_orden_de_cinco_segundos_no_se_corta(self, monkeypatch):
        import numpy as np

        nodo, _reloj = self._nodo(monkeypatch)
        voz = [np.full(480, 0.5) for _ in range(167)]  # 5 s de habla en bloques de 30 ms
        silencio = [np.zeros(480) for _ in range(40)]

        resultado = nodo.execute(_ColaDeAudio(voz + silencio), threshold=0.1)

        assert resultado["success"] is True
        assert resultado["duration"] == pytest.approx(5.8, abs=0.1)  # habla mas el silencio que la termina

    def test_un_microfono_que_deja_de_entregar_audio_no_bloquea(self, monkeypatch):
        nodo, reloj = self._nodo(monkeypatch)
        resultado = nodo.execute(_ColaDeAudio([]), threshold=0.1)
        assert resultado["success"] is False
        assert reloj.ahora >= nodo.capabilities.max_recording_time


class TestCalibracionDelRuido:
    def test_mide_el_ruido_y_no_se_vuelve_sordo_si_alguien_habla(self):
        import numpy as np

        flojo = CalibrationNode("calib").execute(_ColaDeAudio([np.full(480, 0.005)] * 20))
        assert flojo["threshold"] == pytest.approx(0.015)
        hablando = CalibrationNode("calib").execute(_ColaDeAudio([np.full(480, 0.4)] * 20))
        assert hablando["threshold"] == pytest.approx(0.03)

    def test_solo_se_mide_la_primera_vez_que_se_abre_el_microfono(self):
        ear = Ear()
        ear.calibration_node = MagicMock()
        ear.calibration_node.capabilities.sample_rate = 16000
        ear.calibration_node.capabilities.block_duration = 0.03
        ear.calibration_node.execute.return_value = {"success": True, "threshold": 0.02}
        ear.detection_node.execute = MagicMock(return_value={"success": True})
        ear.recording_node.execute = MagicMock(return_value={"success": True, "audio": MagicMock()})
        ear.transcription_node.execute = MagicMock(return_value={"success": True, "text": "hola"})
        with patch("src.ear.listener.sd.InputStream"), \
                patch.object(ear, "check_audio_input", return_value={"available": True}):
            assert [ear.listen(), ear.listen()] == ["hola", "hola"]
        assert ear.calibration_node.execute.call_count == 1


    def test_si_no_llego_audio_no_se_da_por_medido_y_se_repite(self):
        """Un auricular Bluetooth tarda en entregar el primer bloque."""
        assert CalibrationNode("calib").execute(_ColaDeAudio([]))["measured"] is False
        ear = Ear()
        ear.calibration_node = MagicMock()
        ear.calibration_node.capabilities.sample_rate = 16000
        ear.calibration_node.capabilities.block_duration = 0.03
        ear.calibration_node.execute.return_value = {"success": True, "threshold": 0.01, "measured": False}
        ear.detection_node.execute = MagicMock(return_value={"success": True})
        ear.recording_node.execute = MagicMock(return_value={"success": True, "audio": MagicMock()})
        ear.transcription_node.execute = MagicMock(return_value={"success": True, "text": "hola"})
        with patch.object(ear, "check_audio_input", return_value={"available": True}):
            assert [ear.listen(), ear.listen()] == ["hola", "hola"]
        assert ear.calibration_node.execute.call_count == 2


class TestMicrofonoPerdido:
    """Un microfono que falla deja constancia: el bucle espera en vez de girar en vacio."""

    def _con_permiso(self, monkeypatch, *estados):
        """Escritorio que informa de esos estados del microfono, uno por consulta (el ultimo se repite)."""
        from src.desktop import platform_contract as contrato

        pendientes = [contrato.CapabilityStatus[estado] for estado in estados]

        class _Escritorio:
            def capabilities(self):
                estado = pendientes.pop(0) if len(pendientes) > 1 else pendientes[0]
                return {contrato.Capability.AUDIO_INPUT: contrato.CapabilityReport(
                    contrato.Capability.AUDIO_INPUT, estado)}

        monkeypatch.setattr(contrato, "get_desktop_platform", _Escritorio)

    def test_el_que_se_conecta_despues_se_encuentra_sin_reiniciar(self, monkeypatch):
        """PortAudio hace la lista de dispositivos una sola vez, al iniciarse."""
        import src.ear.listener as listener

        self._con_permiso(monkeypatch, "NO_SOPORTADO", "DISPONIBLE")
        ear = Ear()
        assert ear.check_audio_input()["available"] is False
        listener.sd._initialize.assert_not_called()

        assert ear.check_audio_input()["available"] is True

        assert [llamada[0] for llamada in listener.sd.method_calls] == ["_terminate", "_initialize"]

    def test_si_deniegan_el_permiso_con_el_microfono_abierto_se_nota(self, monkeypatch):
        """En macOS el primer aviso sale con el flujo ya abierto; denegado, solo llega silencio."""
        self._con_permiso(monkeypatch, "NO_VERIFICADO", "SIN_PERMISO")
        ear = Ear()
        ear._noise_calibration = {"success": True, "threshold": 0.02}
        ear.detection_node.execute = MagicMock(return_value={"success": False, "audio_received": True})

        assert ear.listen() is None

        assert ear.last_audio_status["status"] == "SIN_PERMISO"
        assert ear.detection_node.execute.call_count == 1

    def test_si_no_se_puede_abrir_queda_como_no_disponible(self):
        ear = Ear()
        ear.last_audio_status = {"available": True, "status": "DISPONIBLE"}
        with patch("src.ear.listener.sd.InputStream", side_effect=OSError("dispositivo ocupado")), \
                patch.object(ear, "check_audio_input", return_value={"available": True}):
            assert ear.listen() is None
        assert ear.last_audio_status["available"] is False
        assert "ocupado" in ear.last_audio_status["detail"]
        assert ear.last_audio_status["instructions"]

    def test_si_deja_de_entregar_audio_tambien(self):
        ear = Ear()
        ear._noise_calibration = {"success": True, "threshold": 0.02}
        ear.detection_node.execute = MagicMock(return_value={"success": False, "audio_received": False})
        with patch("src.ear.listener.sd.InputStream"), \
                patch.object(ear, "check_audio_input", return_value={"available": True}):
            assert ear.listen() is None
        assert ear.last_audio_status["available"] is False
