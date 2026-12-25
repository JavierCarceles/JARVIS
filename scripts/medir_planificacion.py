"""Mide cuanto tarda JARVIS en planificar, sin ejecutar nada (roadmap 17.7).

Uso (desde la raiz del proyecto, con el entorno virtual):

    python scripts/medir_planificacion.py
    python scripts/medir_planificacion.py --veces 50 --guardar medida.json

Planifica abrir y cerrar varias aplicaciones con el catalogo y las acciones de
verdad. No abre ni cierra nada. Para comparar dos versiones, pasarlo en el
mismo equipo antes y despues del cambio.
"""

import argparse
import json
import logging
import statistics
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))


class _ContadorDeLineas(logging.Handler):
    """Cuenta lo que se escribiria en el log, que tambien cuesta."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lineas = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.lineas += 1


def _percentil(valores: list, fraccion: float) -> float:
    ordenados = sorted(valores)
    return ordenados[min(len(ordenados) - 1, int(len(ordenados) * fraccion))]


def medir(veces: int) -> dict:
    """Tiempos en milisegundos, lineas de log, CPU y memoria de ``veces`` planes de cada objetivo."""
    import psutil

    import src.tools  # noqa: F401 - registra las acciones
    from src.hands.apps.applications_core import get_application_manager
    from src.hands.planner.node import Goal, application_state_key
    from src.hands.planner.planner import Planner

    contador = _ContadorDeLineas()
    raiz_log = logging.getLogger()
    raiz_log.setLevel(logging.DEBUG)
    raiz_log.addHandler(contador)
    try:
        inicio = time.perf_counter()
        planificador = Planner()
        planificador.configure_astar_planning(graph_type="application")
        preparar_ms = (time.perf_counter() - inicio) * 1000

        nombres = [app.name for app in list(get_application_manager().applications.values())[:3]]
        tiempos, estados = [], {}
        contador.lineas = 0
        cpu = time.process_time()
        for _ in range(veces):
            for nombre in nombres:
                clave = application_state_key(nombre)
                for tipo, abierta in (("open_application", False), ("close_application", True)):
                    objetivo = Goal(id=tipo, type=tipo, target=nombre, description=f"{tipo} {nombre}")
                    comienzo = time.perf_counter()
                    plan = planificador.plan(objetivo, {f"{clave}_open": abierta, f"{clave}_closed": not abierta})
                    tiempos.append((time.perf_counter() - comienzo) * 1000)
                    estado = str(getattr(plan.status, "value", plan.status))
                    estados[estado] = estados.get(estado, 0) + 1
        return {
            "aplicaciones": len(get_application_manager().applications),
            "planes": len(tiempos),
            "estados": estados,
            "preparar_grafo_ms": round(preparar_ms, 1),
            "media_ms": round(statistics.mean(tiempos), 2),
            "p95_ms": round(_percentil(tiempos, 0.95), 2),
            "cpu_por_plan_ms": round((time.process_time() - cpu) * 1000 / len(tiempos), 2),
            "lineas_de_log_por_plan": round(contador.lineas / len(tiempos), 1),
            "memoria_mb": round(psutil.Process().memory_info().rss / 1_048_576, 1),
        }
    finally:
        raiz_log.removeHandler(contador)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--veces", type=int, default=10, help="planes de cada objetivo (por defecto, 10)")
    parser.add_argument("--guardar", help="fichero JSON donde dejar el resultado")
    opciones = parser.parse_args()
    texto = json.dumps(medir(max(1, opciones.veces)), ensure_ascii=False, indent=2)
    print(texto)
    if opciones.guardar:
        Path(opciones.guardar).write_text(texto + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
