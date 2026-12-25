# -*- coding: ascii -*-
"""
Inventario de los ficheros del proyecto en este equipo (21.2, 21.12, 21.17).

Solo lee: ruta, tipo, tamano, fecha y SHA-256 de cada fichero, sin seguir enlaces.
El detalle se guarda FUERA del proyecto (por defecto en ``~/JARVIS_auditoria``); por
pantalla sale un resumen sin nombres de ficheros de datos ni de logs, que se puede
compartir. Con ``--comparar`` dice que ha cambiado desde un inventario anterior.

    python scripts/inventario_proyecto.py
    python scripts/inventario_proyecto.py --comparar ~/JARVIS_auditoria/inventario_X.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Sequence

RAIZ = Path(__file__).resolve().parents[1]
# Carpetas que se cuentan enteras, sin listar lo que llevan dentro.
AGREGADOS = {".git", "venv", ".venv", "__pycache__", ".pytest_cache", ".cache", ".claude-flow", ".swarm"}
LIMITE_HASH = 64 * 1024 * 1024
MAYORES = 30
PRIVADO = {"dato_persistente", "log", "temporal", "generado"}

_POR_CARPETA = {
    "logs": "log", "temp": "temporal", "salidas_windows": "generado", "salidas_mac": "generado",
    "outputs": "generado", "models": "modelo", "data": "dato_persistente", "config": "configuracion",
    "tests": "test", "src": "codigo", "scripts": "herramienta", "docs": "documentacion",
    "mejora": "documentacion", "memoria": "documentacion",
}
_POR_EXTENSION = {
    ".log": "log", ".tmp": "temporal", ".bak": "temporal", ".bak_import": "temporal", ".py": "codigo",
    ".bat": "herramienta", ".ps1": "herramienta", ".command": "herramienta",
    ".md": "documentacion", ".txt": "documentacion",
}


def clasificar(ruta: str) -> str:
    """Categoria de una ruta relativa (con ``/``) por su carpeta y su extension."""
    partes = PurePosixPath(ruta).parts
    if {"venv", ".venv"} & set(partes):
        return "dependencia"
    if AGREGADOS & set(partes):
        return "cache"
    por_extension = _POR_EXTENSION.get(PurePosixPath(ruta).suffix.lower())
    if por_extension in ("log", "temporal"):
        return por_extension
    if ruta.startswith("data/knowledge/"):
        return "conocimiento"
    if ruta.startswith("docs/requirements/"):
        return "herramienta"
    return _POR_CARPETA.get(partes[0] if len(partes) > 1 else "", por_extension or "otro")


def _sha256(ruta: Path) -> str:
    resumen = hashlib.sha256()
    with ruta.open("rb") as fichero:
        while bloque := fichero.read(1024 * 1024):
            resumen.update(bloque)
    return resumen.hexdigest()


def _es_enlace(ruta: str) -> bool:
    """Enlace simbolico o union de Windows: no se entra en ninguno."""
    return os.path.islink(ruta) or getattr(os.path, "isjunction", lambda _ruta: False)(ruta)


def _tamano_total(carpeta: str) -> Dict[str, int]:
    ficheros = tamano = 0
    for base, _carpetas, nombres in os.walk(carpeta):
        for nombre in nombres:
            try:
                tamano += os.lstat(os.path.join(base, nombre)).st_size
                ficheros += 1
            except OSError:
                continue  # desaparecio mientras se contaba
    return {"ficheros": ficheros, "tamano": tamano}


def inventariar(raiz: Path, limite_hash: int = LIMITE_HASH) -> Dict[str, Any]:
    """Entradas de ``raiz`` y lo que no se ha podido inspeccionar, con su causa."""
    entradas: List[Dict[str, Any]] = []
    problemas: List[Dict[str, str]] = []

    def anota(ruta: str, tipo: str, **campos: Any) -> Dict[str, Any]:
        relativa = os.path.relpath(ruta, raiz).replace(os.sep, "/")
        entrada = {"ruta": relativa, "tipo": tipo, "categoria": clasificar(relativa), **campos}
        entradas.append(entrada)
        return entrada

    def problema(ruta: str, exc: OSError) -> None:
        problemas.append({"ruta": os.path.relpath(ruta, raiz).replace(os.sep, "/"), "causa": type(exc).__name__})

    for base, carpetas, nombres in os.walk(raiz, onerror=lambda exc: problema(exc.filename or str(raiz), exc)):
        for nombre in list(carpetas):
            ruta = os.path.join(base, nombre)
            if _es_enlace(ruta):
                anota(ruta, "enlace")
            elif nombre in AGREGADOS:
                anota(ruta, "agregado", **_tamano_total(ruta))
            else:
                continue
            carpetas.remove(nombre)
        for nombre in nombres:
            ruta = os.path.join(base, nombre)
            try:
                if _es_enlace(ruta):
                    anota(ruta, "enlace")
                    continue
                datos = os.lstat(ruta)
                entrada = anota(ruta, "fichero", tamano=datos.st_size, modificado=int(datos.st_mtime), sha256=None)
                if datos.st_size <= limite_hash:
                    entrada["sha256"] = _sha256(Path(ruta))
            except OSError as exc:
                problema(ruta, exc)
    entradas.sort(key=lambda entrada: entrada["ruta"])
    return {"entradas": entradas, "no_inspeccionado": problemas}


def resumir(entradas: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Totales por categoria, los ficheros mayores y los grupos de ficheros identicos."""
    totales: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    iguales: Dict[str, List[str]] = defaultdict(list)
    for entrada in entradas:
        total = totales[entrada["categoria"]]
        total[0] += entrada.get("ficheros", 1)
        total[1] += entrada.get("tamano", 0)
        if entrada.get("sha256") and entrada["tamano"] > 0:
            iguales[entrada["sha256"]].append(entrada["ruta"])
    con_tamano = sorted(entradas, key=lambda entrada: -entrada.get("tamano", 0))
    return {
        "por_categoria": {nombre: {"ficheros": n, "bytes": tamano} for nombre, (n, tamano) in sorted(totales.items())},
        "mayores": [[entrada["ruta"], entrada.get("tamano", 0)] for entrada in con_tamano[:MAYORES]],
        "duplicados": [rutas for rutas in iguales.values() if len(rutas) > 1],
    }


def comparar(antes: Sequence[Dict[str, Any]], despues: Sequence[Dict[str, Any]]) -> Dict[str, List[str]]:
    """Rutas quitadas, anadidas y cambiadas entre dos inventarios."""
    def firmas(entradas: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        return {e["ruta"]: e.get("sha256") or e.get("tamano") for e in entradas if e["tipo"] == "fichero"}

    viejas, nuevas = firmas(antes), firmas(despues)
    return {
        "quitados": sorted(viejas.keys() - nuevas.keys()),
        "anadidos": sorted(nuevas.keys() - viejas.keys()),
        "cambiados": sorted(ruta for ruta in viejas.keys() & nuevas.keys() if viejas[ruta] != nuevas[ruta]),
    }


def _ruta_publica(ruta: str) -> str:
    """La ruta tal cual o, si es de datos, logs o temporales, solo su carpeta."""
    if clasificar(ruta) not in PRIVADO:
        return ruta
    return "/".join(PurePosixPath(ruta).parts[:-1][:2]) + "/..."


def texto_publico(inventario: Dict[str, Any], diferencias: Optional[Dict[str, List[str]]] = None) -> str:
    """Resumen que se puede compartir: sin nombres de ficheros de datos y sin la ruta de la carpeta del usuario."""
    resumen = resumir(inventario["entradas"])
    lineas = ["== Totales por categoria (ficheros, MB)"]
    lineas += ["%-18s %7d %10.1f" % (nombre, total["ficheros"], total["bytes"] / 1e6)
               for nombre, total in resumen["por_categoria"].items()]
    lineas.append("== Los %d mayores (MB)" % MAYORES)
    lineas += ["%10.1f  %s" % (tamano / 1e6, _ruta_publica(ruta)) for ruta, tamano in resumen["mayores"]]
    lineas.append("== Grupos de ficheros identicos: %d" % len(resumen["duplicados"]))
    lineas += ["  " + " = ".join(sorted({_ruta_publica(ruta) for ruta in grupo})) for grupo in resumen["duplicados"]]
    lineas.append("== Sin inspeccionar: %d" % len(inventario["no_inspeccionado"]))
    lineas += ["  %s: %s" % (_ruta_publica(item["ruta"]), item["causa"]) for item in inventario["no_inspeccionado"]]
    for nombre, rutas in (diferencias or {}).items():
        lineas.append("== %s: %d" % (nombre.capitalize(), len(rutas)))
        lineas += ["  " + ruta for ruta in sorted({_ruta_publica(ruta) for ruta in rutas})]
    return "\n".join(lineas)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Inventario de solo lectura de los ficheros del proyecto.")
    parser.add_argument("--raiz", type=Path, default=RAIZ)
    parser.add_argument("--salida", type=Path, default=Path.home() / "JARVIS_auditoria")
    parser.add_argument("--comparar", type=Path, help="inventario anterior (.json)")
    args = parser.parse_args(argv)
    raiz, salida = args.raiz.resolve(), args.salida.expanduser().resolve()
    if salida.is_relative_to(raiz):
        print("La carpeta de salida tiene que estar fuera del proyecto: %s" % salida)
        return 2
    anterior = None
    if args.comparar:
        try:
            anterior = json.loads(args.comparar.expanduser().read_text(encoding="utf-8"))["entradas"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print("No se puede leer el inventario anterior: %s" % exc)
            return 2
    inventario = inventariar(raiz)
    salida.mkdir(parents=True, exist_ok=True)
    fichero = salida / ("inventario_%s_%s.json" % (sys.platform, time.strftime("%Y%m%d_%H%M%S")))
    datos = {"version": 1, "proyecto": raiz.name, "plataforma": sys.platform, **inventario}
    fichero.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    print(texto_publico(inventario, comparar(anterior, inventario["entradas"]) if anterior is not None else None))
    print("== Detalle en la carpeta %s de tu usuario: %s" % (salida.name, fichero.name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
