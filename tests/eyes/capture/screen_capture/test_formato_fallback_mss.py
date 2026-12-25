"""El fallback mss de DXcamCapture entrega el mismo formato que dxcam (ERR-0056).

Con dobles de la camara y de mss: los tests valen igual en Windows y en macOS.
"""

from types import SimpleNamespace

import numpy as np

from src.eyes.capture.screen_capture import AdaptiveCapture, DXcamCapture

ALTO, ANCHO = 6, 8
AZUL, VERDE, ROJO = 10, 20, 30


class _MssFalso:
    """MssCapture que devuelve el monitor entero en BGRA."""

    available = True
    error = None

    def capture_monitor(self, _monitor_num):
        pantalla = np.empty((ALTO, ANCHO, 4), dtype=np.uint8)
        pantalla[:] = (AZUL, VERDE, ROJO, 255)
        pantalla[2, 3] = (0, 0, 200, 255)
        return pantalla


class _CamaraDxcamFalsa:
    """Entrega un frame RGB y despues lo repite, como una pantalla quieta."""

    is_capturing = True
    is_released = False
    backend = "dxgi"
    latest_frame_time = 1.0
    latest_frame_ticks = 1

    def grab(self):
        frame = np.empty((ALTO, ANCHO, 3), dtype=np.uint8)
        frame[:] = (ROJO, VERDE, AZUL)
        frame[2, 3] = (200, 0, 0)
        return frame


def _captura(region=None, camara=None):
    captura = DXcamCapture(output_idx=0, region=region)
    captura._camera = camara
    captura._monitor_info = SimpleNamespace(monitor_id=1)
    captura._mss_fallback = _MssFalso()
    return captura


def test_el_fallback_entrega_rgb_de_tres_canales():
    captura = _captura()

    frame = captura.grab()

    assert captura.effective_backend == "mss"
    assert frame.shape == (ALTO, ANCHO, 3)
    assert frame[0, 0].tolist() == [ROJO, VERDE, AZUL]


def test_el_fallback_recorta_la_region_pedida():
    captura = _captura(region=(3, 2, 7, 5))

    frame = captura.grab()

    assert frame.shape == (3, 4, 3)
    assert frame[0, 0].tolist() == [200, 0, 0]


def test_alternar_dxcam_y_mss_con_la_pantalla_quieta_no_es_transicion():
    reloj = SimpleNamespace(ahora=0.0)
    adaptativa = AdaptiveCapture(
        camera=_captura(camara=_CamaraDxcamFalsa()),
        clock=lambda: reloj.ahora,
        low_cadence_fps=10.0,
    )

    backends, transiciones = [], []
    for _ in range(3):
        reloj.ahora += 0.2
        entrega = adaptativa.grab_adaptive()
        backends.append(entrega.backend)
        transiciones.append(entrega.transition_detected)

    assert backends == ["dxgi", "mss", "dxgi"]
    assert transiciones == [False, False, False]
