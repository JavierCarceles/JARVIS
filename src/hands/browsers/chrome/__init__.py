"""
Modulo especifico para Google Chrome.

Las acciones se registran al importar ``chrome.py`` con su decorador; aqui no
se vuelven a registrar: las envolturas que habia pisaban esas acciones
(``calibrar_chrome`` perdia su parametro ``pantalla``).
"""

from src.hands.browsers.chrome.chrome import (
    abrir_chrome,
    abrir_chrome_pantalla,
    get_chrome_commands,
)
from src.hands.browsers.chrome.chrome_calibrator import ChromeCalibrator, calibrar_chrome

__all__ = [
    "abrir_chrome",
    "abrir_chrome_pantalla",
    "get_chrome_commands",
    "ChromeCalibrator",
    "calibrar_chrome",
]
