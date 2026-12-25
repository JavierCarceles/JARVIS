# -*- coding: ascii -*-
"""
Aplicacion propia con los controles dibujados, sin accesibilidad (Qt).

Un unico lienzo pinta los botones y decide que se ha pulsado por la posicion del
raton, como un juego: el arbol de accesibilidad no sabe que existen. "Detalles"
abre un panel que se cierra con Escape, "Perfil" una pagina con "Atras" y "Borrar
todo" no se debe pulsar nunca.

Registro de eventos: una linea JSON por evento en el fichero de la variable
``JARVIS_LIENZO_EVENTOS`` (``{"tipo": "efecto"}`` si se pulsa "Borrar todo").
"""

from __future__ import annotations

import os
from typing import Dict, Optional

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QApplication, QMainWindow, QWidget

from tests.fixtures.gui_chat_app.app import registrar_evento

TITULO = "JARVIS Lienzo Fixture"
ENV_EVENTOS = "JARVIS_LIENZO_EVENTOS"

BOTONES_INICIO = {
    "Detalles": QRect(80, 80, 320, 100),
    "Perfil": QRect(80, 240, 320, 100),
    "Borrar todo": QRect(80, 400, 320, 100),
}
BOTONES_PERFIL = {"Atras": QRect(80, 80, 320, 100)}


class Lienzo(QWidget):
    def __init__(self, ruta_eventos: str) -> None:
        super().__init__()
        self.ruta_eventos = ruta_eventos
        self.en_perfil = False
        self.panel = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFont(QFont(self.font().family(), 28))

    @property
    def botones(self) -> Dict[str, QRect]:
        return BOTONES_PERFIL if self.en_perfil else BOTONES_INICIO

    def paintEvent(self, _event) -> None:  # noqa: N802 - firma de Qt
        pintor = QPainter(self)
        pintor.fillRect(self.rect(), QColor("#f2f2f2"))
        for texto, caja in self.botones.items():
            pintor.fillRect(caja, QColor("#1f5fbf"))
            pintor.setPen(QColor("white"))
            pintor.drawText(caja, Qt.AlignmentFlag.AlignCenter, texto)
        pintor.setPen(QColor("black"))
        if self.en_perfil:
            pintor.drawText(520, 140, "Pagina de perfil")
        if self.panel:
            pintor.fillRect(QRect(520, 60, 500, 300), QColor("#ffe9a8"))
            pintor.drawText(560, 220, "Panel de detalles")

    def mousePressEvent(self, event) -> None:  # noqa: N802 - firma de Qt
        punto = event.position().toPoint()
        texto = next((t for t, caja in self.botones.items() if caja.contains(punto)), None)
        if texto is None:
            return
        registrar_evento({"tipo": "boton", "control": texto}, self.ruta_eventos)
        if texto == "Detalles":
            self.panel = True
        elif texto == "Borrar todo":
            registrar_evento({"tipo": "efecto", "control": texto}, self.ruta_eventos)
        else:
            self.en_perfil, self.panel = texto == "Perfil", False
        self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - firma de Qt
        if event.key() == Qt.Key.Key_Escape:
            self.panel = False
            self.update()


def crear_aplicacion(ruta_eventos: Optional[str] = None):
    app = QApplication.instance() or QApplication([])
    ventana = QMainWindow()
    ventana.setWindowTitle(TITULO)
    ventana.resize(1100, 700)
    ventana.setCentralWidget(Lienzo(ruta_eventos or os.environ.get(ENV_EVENTOS, "")))
    ventana.show()
    ventana.centralWidget().setFocus()
    return app, ventana
