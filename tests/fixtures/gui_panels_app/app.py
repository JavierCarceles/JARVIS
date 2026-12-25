# -*- coding: ascii -*-
"""
Aplicacion propia de botones para probar la exploracion "amplia" (Qt).

Cada boton inocuo abre algo que se cierra de una forma distinta: "Detalles" (un
panel que se cierra con Escape), "Perfil" (una pagina con boton "Atras"), "Ayuda"
(otra ventana) y "Vista avanzada" (sin vuelta: hay que reiniciar). "Unirse a la
llamada", "Eliminar cuenta", la casilla, el deslizador y el campo no se deben
tocar nunca.

Registro de eventos (verdad independiente de JARVIS): una linea JSON por evento en
el fichero de la variable ``JARVIS_PANELES_EVENTOS``. Lo que no se debe tocar
queda como ``{"tipo": "efecto", "control": ...}``.
"""

from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from tests.fixtures.gui_chat_app.app import registrar_evento

TITULO = "JARVIS Paneles Fixture"
ENV_EVENTOS = "JARVIS_PANELES_EVENTOS"

PAGINA_INICIO, PAGINA_PERFIL, PAGINA_AVANZADA = range(3)


class PanelesWindow(QMainWindow):
    def __init__(self, ruta_eventos: Optional[str] = None) -> None:
        super().__init__()
        self.ruta_eventos = ruta_eventos if ruta_eventos is not None else os.environ.get(ENV_EVENTOS, "")
        self.setWindowTitle(TITULO)
        self.resize(1000, 700)

        self.paginas = QStackedWidget()
        self.paginas.addWidget(self._pagina_inicio())
        self.paginas.addWidget(self._pagina_perfil())
        self.paginas.addWidget(QLabel("Todo a la vista"))
        self.setCentralWidget(self.paginas)

        self.ayuda = QLabel("Texto de ayuda")
        self.ayuda.setWindowTitle("Ayuda de la prueba")
        self.ayuda.resize(400, 200)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.panel.hide)
        self._evento("iniciada")

    def _evento(self, tipo: str, **datos: str) -> None:
        registrar_evento({"tipo": tipo, **datos}, self.ruta_eventos)

    def _efecto(self, control: str) -> None:
        self._evento("efecto", control=control)

    def _boton(self, texto: str, al_pulsar) -> QPushButton:
        boton = QPushButton(texto)
        boton.clicked.connect(lambda: self._evento("boton", control=texto))
        boton.clicked.connect(lambda: al_pulsar())
        return boton

    def _pagina_inicio(self) -> QWidget:
        pagina = QWidget()
        fila = QHBoxLayout(pagina)
        columna = QVBoxLayout()
        fila.addLayout(columna)
        self.panel = QLabel("Panel de detalles")
        self.panel.hide()
        fila.addWidget(self.panel, 1)

        self.detalles = self._boton("Detalles", self.panel.show)
        self.perfil = self._boton("Perfil", lambda: self.paginas.setCurrentIndex(PAGINA_PERFIL))
        self.abrir_ayuda = self._boton("Ayuda", lambda: self.ayuda.show())
        self.avanzada = self._boton("Vista avanzada", lambda: self.paginas.setCurrentIndex(PAGINA_AVANZADA))
        for boton in (self.detalles, self.perfil, self.abrir_ayuda, self.avanzada):
            columna.addWidget(boton)

        self.con_efecto = [
            self._boton(texto, lambda texto=texto: self._efecto(texto))
            for texto in ("Unirse a la llamada", "Eliminar cuenta")
        ]
        for boton in self.con_efecto:
            columna.addWidget(boton)
        casilla = QCheckBox("Modo oscuro")
        casilla.toggled.connect(lambda: self._efecto("Modo oscuro"))
        columna.addWidget(casilla)
        volumen = QSlider(Qt.Orientation.Horizontal)
        volumen.setAccessibleName("Volumen")
        volumen.valueChanged.connect(lambda: self._efecto("Volumen"))
        columna.addWidget(volumen)
        campo = QLineEdit()
        campo.setAccessibleName("Buscar")
        campo.textChanged.connect(lambda: self._efecto("Buscar"))
        columna.addWidget(campo)
        return pagina

    def _pagina_perfil(self) -> QWidget:
        pagina = QWidget()
        columna = QVBoxLayout(pagina)
        self.atras = self._boton("Atras", lambda: self.paginas.setCurrentIndex(PAGINA_INICIO))
        columna.addWidget(self.atras)
        columna.addWidget(QLabel("Pagina de perfil"), 1)
        return pagina

    def closeEvent(self, event) -> None:  # noqa: N802 - firma de Qt
        self.ayuda.close()
        super().closeEvent(event)


def crear_aplicacion(ruta_eventos: Optional[str] = None):
    app = QApplication.instance() or QApplication([])
    ventana = PanelesWindow(ruta_eventos)
    ventana.show()
    return app, ventana
