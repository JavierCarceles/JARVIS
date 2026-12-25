# -*- coding: ascii -*-
"""
Comprueba que los datos que viajan por git no llevan nada de un equipo concreto (22.2.6, 22.8.3).

El repositorio es publico y se copia a otros ordenadores: una ruta con el nombre
del usuario, el identificador del equipo o el PID de una ventana no pintan nada
ahi. Dice en que fichero y en que clave estan, nunca su valor. Solo lee.

    python scripts/datos_portables.py      (codigo 1 si encuentra algo)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Iterator, List, Sequence, Tuple

RAIZ = Path(__file__).resolve().parents[1]
FICHEROS = (
    "config/config.json", "config/command_aliases.json", "config/automejora.json",
    "data/knowledge/applications.json", "data/knowledge/capabilities.json", "data/knowledge/entities.json",
    "data/knowledge/catalogo_inicial.json",
)
# En cualquier punto del texto ("candidato:C:/Users/ana/x.exe") o solo al principio.
RUTAS_DE_USUARIO = (":/users/", " /users/", " /home/")
RAICES_DE_UN_EQUIPO = ("/volumes/", "/private/", "//")
CLAVES_DE_UN_EQUIPO = {
    "machine_id", "pid", "root_pid", "owned_pids", "hwnd", "owned_hwnds", "window_id", "coordinates", "calibration_data",
    "ui_state_map",  # los textos que habia en pantalla al calibrar
}


def _es_ruta_de_un_equipo(texto: str) -> bool:
    ruta = " " + texto.strip().lower().replace("\\", "/")
    if any(marca in ruta for marca in RUTAS_DE_USUARIO) or ruta[1:].startswith(RAICES_DE_UN_EQUIPO):
        return True
    # Otra unidad que no es la del sistema: "D:/Juegos/x.exe" solo existe en un equipo.
    return ruta[1:2].isalpha() and ruta[1] != "c" and ruta[2:4] == ":/"


def _recorre(valor: Any, donde: str = "") -> Iterator[Tuple[str, str]]:
    if isinstance(valor, dict):
        for clave, contenido in valor.items():
            if _es_ruta_de_un_equipo(str(clave)):
                yield donde or "(raiz)", "ruta de un equipo en una clave"
                continue
            aqui = "%s.%s" % (donde, clave) if donde else str(clave)
            if str(clave).lower() in CLAVES_DE_UN_EQUIPO and contenido:
                yield aqui, "dato de un equipo"
            else:
                yield from _recorre(contenido, aqui)
    elif isinstance(valor, list):
        for indice, contenido in enumerate(valor):
            yield from _recorre(contenido, "%s[%d]" % (donde, indice))
    elif isinstance(valor, str) and _es_ruta_de_un_equipo(valor):
        yield donde, "ruta de un equipo"


def hallazgos(raiz: Path = RAIZ, ficheros: Sequence[str] = FICHEROS) -> List[str]:
    """``fichero: clave: motivo`` de cada dato que no deberia viajar; un fichero ausente no cuenta."""
    encontrados = []
    for nombre in ficheros:
        ruta = raiz / nombre
        if not ruta.is_file():
            continue
        try:
            datos = json.loads(ruta.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            encontrados.append("%s: no se puede leer (%s)" % (nombre, type(exc).__name__))
            continue
        encontrados += ["%s: %s: %s" % (nombre, donde, motivo) for donde, motivo in _recorre(datos)]
    return encontrados


def main() -> int:
    encontrados = hallazgos()
    for linea in encontrados:
        print(linea)
    print("Datos de un equipo en ficheros que viajan por git: %d" % len(encontrados))
    return 1 if encontrados else 0


if __name__ == "__main__":
    sys.exit(main())
