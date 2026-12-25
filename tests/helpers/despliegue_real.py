# -*- coding: ascii -*-
"""
``main.py`` de verdad, lanzado como lo lanzaria una persona y manejado por teclado.

Lo usan las pruebas de despliegue (``JARVIS_TEST_DESPLIEGUE_REAL=1``). Arranca con
``--texto --sin-inventario``: no usa el microfono ni escanea el disco. Solo se cierra
el proceso que se ha lanzado aqui.
"""

from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import List

RAIZ = Path(__file__).resolve().parents[2]
LISTO = "Sistema Jarvis listo"
RESPUESTA = "JARVIS: "
# Con "> " delante si JARVIS ya estaba esperando la orden siguiente.
_LINEA_DE_REGISTRO = re.compile(r"(?:> )?\d\d:\d\d:\d\d ")


def exigir_despliegue_real() -> None:
    if os.environ.get("JARVIS_TEST_DESPLIEGUE_REAL") != "1":
        raise unittest.SkipTest("Establecer JARVIS_TEST_DESPLIEGUE_REAL=1 para lanzar main.py de verdad")


class JarvisPorTeclado:
    """Un JARVIS en marcha: ``ordenar`` escribe una orden y devuelve lo que contesta."""

    def __init__(self, espera_arranque: float = 300.0) -> None:
        self.salida: List[str] = []
        self._lineas: "queue.Queue[str]" = queue.Queue()
        self.proceso = subprocess.Popen(
            [sys.executable, "-u", "main.py", "--texto", "--sin-inventario"], cwd=str(RAIZ),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        threading.Thread(target=self._leer, daemon=True).start()
        try:
            self.esperar(LISTO, espera_arranque)
        except BaseException:
            self.liberar()  # si no llega a estar listo no se deja un JARVIS suelto
            raise

    def _leer(self) -> None:
        assert self.proceso.stdout is not None
        for linea in self.proceso.stdout:
            self._lineas.put(linea.rstrip())

    def esperar(self, texto: str, limite: float) -> str:
        """La primera linea nueva que contiene ``texto``; falla con lo ultimo que ha salido si no llega."""
        fin = time.monotonic() + limite
        while time.monotonic() < fin:
            try:
                linea = self._lineas.get(timeout=0.5)
            except queue.Empty:
                if self.proceso.poll() is not None:
                    break
                continue
            self.salida.append(linea)
            if texto in linea:
                return linea
        raise AssertionError("no aparece %r en %.0f s. Ultimas lineas:\n%s" % (texto, limite, "\n".join(self.salida[-25:])))

    def _recoger(self) -> None:
        """Pasa a ``salida`` lo que ya ha llegado: algo que JARVIS dijo tarde no contesta a la orden siguiente."""
        while not self._lineas.empty():
            self.salida.append(self._lineas.get_nowait())

    def ordenar(self, orden: str, limite: float = 180.0) -> str:
        assert self.proceso.stdin is not None
        self._recoger()
        self.proceso.stdin.write(orden + "\n")
        self.proceso.stdin.flush()
        dicho = [self.esperar(RESPUESTA, limite).split(RESPUESTA, 1)[1]]
        while True:  # si contesta en varias lineas, solo la primera lleva la hora y su nombre
            try:
                linea = self._lineas.get(timeout=0.5)
            except queue.Empty:
                break
            self.salida.append(linea)
            if _LINEA_DE_REGISTRO.match(linea):
                break
            dicho.append(linea)
        return "\n".join(dicho).strip()

    def apagar(self, limite: float = 90.0) -> int:
        """Cierra la entrada, que apaga JARVIS como Ctrl+C, y devuelve su codigo de salida."""
        assert self.proceso.stdin is not None
        self.proceso.stdin.close()
        return self.proceso.wait(timeout=limite)

    def liberar(self) -> None:
        """Si sigue vivo, se cierra: solo este proceso."""
        if self.proceso.poll() is None:
            self.proceso.terminate()
            try:
                self.proceso.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proceso.kill()
