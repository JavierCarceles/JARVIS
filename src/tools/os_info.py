"""
Informacion del sistema para Jarvis con arquitectura de planificacion.

Este modulo proporciona informacion estructurada del sistema para construir
el estado del mundo (FASE 3) y soportar la planificacion jerarquica.

Recoge:
- Uso de CPU y memoria
- Estado del disco
- Informacion de ventanas y aplicaciones
- Recursos del sistema
- Contexto para planificacion

Integrado con:
- Estado del mundo (FASE 3)
- Memoria de dominio (FASE 5)
- Sistema de planificacion
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional
from dataclasses import dataclass
from enum import Enum

import psutil

from src.core.log import get_logger
from src.desktop.platform_contract import WindowInfo, get_desktop_platform

logger = get_logger(__name__)


class SystemHealth(Enum):
    """Estados de salud del sistema."""
    EXCELLENT = "excellent"
    GOOD = "good"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass
class ApplicationWindow:
    """Informacion de una ventana de aplicacion."""
    title: str
    process_name: str
    handle: int
    position: tuple[int, int]
    size: tuple[int, int]
    is_visible: bool
    is_minimized: bool
    is_maximized: bool
    monitor: int
    
    def to_dict(self) -> Dict[str, Any]:
        """Convierte a diccionario."""
        return {
            "title": self.title,
            "process_name": self.process_name,
            "handle": self.handle,
            "position": self.position,
            "size": self.size,
            "is_visible": self.is_visible,
            "is_minimized": self.is_minimized,
            "is_maximized": self.is_maximized,
            "monitor": self.monitor
        }


@dataclass
class SystemResources:
    """Recursos del sistema."""
    cpu_percent: float
    ram_total_gb: float
    ram_used_percent: float
    disk_free_gb: float
    disk_total_gb: float
    disk_used_percent: float
    battery_percent: Optional[float]
    battery_power_plugged: bool
    system_health: SystemHealth
    timestamp: float
    
    def to_dict(self) -> Dict[str, Any]:
        """Convierte a diccionario."""
        return {
            "cpu_percent": self.cpu_percent,
            "ram_total_gb": self.ram_total_gb,
            "ram_used_percent": self.ram_used_percent,
            "disk_free_gb": self.disk_free_gb,
            "disk_total_gb": self.disk_total_gb,
            "disk_used_percent": self.disk_used_percent,
            "battery_percent": self.battery_percent,
            "battery_power_plugged": self.battery_power_plugged,
            "system_health": self.system_health.value,
            "timestamp": self.timestamp
        }


@dataclass
class SystemContext:
    """Contexto completo del sistema para planificacion."""
    resources: SystemResources
    active_windows: List[ApplicationWindow]
    focused_window: Optional[ApplicationWindow]
    running_processes: List[str]
    system_time: str
    uptime_seconds: float
    
    def to_dict(self) -> Dict[str, Any]:
        """Convierte a diccionario para estado del mundo."""
        return {
            "resources": self.resources.to_dict(),
            "active_windows": [w.to_dict() for w in self.active_windows],
            "focused_window": self.focused_window.to_dict() if self.focused_window else None,
            "running_processes": self.running_processes,
            "system_time": self.system_time,
            "uptime_seconds": self.uptime_seconds
        }


def _get_system_drive() -> str:
    """
    Obtiene la unidad del sistema.

    En Windows utiliza SystemDrive (normalmente C:).
    En otros sistemas utiliza la raiz '/'.
    """
    system_drive = os.environ.get("SystemDrive")

    if system_drive:
        return f"{system_drive}{os.sep}"

    return os.path.abspath(os.sep)


def _calculate_system_health(cpu_percent: float, ram_percent: float, disk_percent: float) -> SystemHealth:
    """Calcula la salud del sistema basada en recursos."""
    if cpu_percent > 90 or ram_percent > 90 or disk_percent > 95:
        return SystemHealth.CRITICAL
    elif cpu_percent > 75 or ram_percent > 75 or disk_percent > 85:
        return SystemHealth.WARNING
    elif cpu_percent > 50 or ram_percent > 50 or disk_percent > 70:
        return SystemHealth.GOOD
    else:
        return SystemHealth.EXCELLENT


def get_system_stats() -> Dict[str, Any]:
    """
    Lee el estado de CPU, memoria RAM y disco.

    Returns:
        Diccionario con:
        - cpu: porcentaje de uso de CPU.
        - ram_total: RAM total en GB.
        - ram_percent: porcentaje de RAM utilizada.
        - disk_free: espacio libre de la unidad del sistema en GB.
    """
    try:
        # Se mide en cada peticion al modelo: 0.1 s es lo minimo que da un valor con sentido.
        cpu_usage = float(psutil.cpu_percent(interval=0.1))

        ram = psutil.virtual_memory()
        ram_total_gb = round(
            ram.total / (1024 ** 3),
            2,
        )
        ram_used_percent = float(ram.percent)

        system_drive = _get_system_drive()
        disk = psutil.disk_usage(system_drive)
        disk_free_gb = round(
            disk.free / (1024 ** 3),
            2,
        )
        disk_total_gb = round(
            disk.total / (1024 ** 3),
            2,
        )
        disk_used_percent = round(
            disk.percent,
            2,
        )

        return {
            "cpu": cpu_usage,
            "ram_total": ram_total_gb,
            "ram_percent": ram_used_percent,
            "disk_free": disk_free_gb,
            "disk_total": disk_total_gb,
            "disk_percent": disk_used_percent,
        }

    except Exception as exc:
        logger.debug("get_system_stats: %s", exc)

        # Mantenemos la misma estructura de retorno para que el resto del
        # proyecto pueda consumirla incluso cuando una metrica falle.
        return {
            "cpu": 0.0,
            "ram_total": 0.0,
            "ram_percent": 0.0,
            "disk_free": 0.0,
            "disk_total": 0.0,
            "disk_percent": 0.0,
        }


def get_battery_info() -> Optional[Dict[str, Any]]:
    """Obtiene informacion de la bateria."""
    try:
        battery = psutil.sensors_battery()
        if battery:
            return {
                "percent": battery.percent,
                "power_plugged": battery.power_plugged,
                "secsleft": battery.secsleft
            }
    except Exception as exc:
        logger.debug(f"No se pudo obtener informacion de bateria: {exc}")
    
    return None


def _to_application_window(window: WindowInfo) -> Optional[ApplicationWindow]:
    """Ventana del adaptador de escritorio en el formato de este modulo; None si no se ve."""
    bounds, title = window.bounds, window.title.strip()
    if not title or window.is_minimized or bounds is None or not bounds.is_valid():
        return None
    left, top = int(bounds.left), int(bounds.top)
    # En macOS la identidad es el bundle id y el nombre del programa va aparte.
    program = str(window.extra.get("owner_name") or window.app_identity)
    return ApplicationWindow(
        title=title,
        process_name=program.lower().removesuffix(".exe") or "unknown",
        handle=int(window.window_id),
        position=(left, top),
        size=(int(bounds.width), int(bounds.height)),
        is_visible=window.is_visible,
        is_minimized=window.is_minimized,
        is_maximized=window.is_maximized,
        monitor=_get_monitor_from_position(left, top),
    )


def get_open_windows() -> List[ApplicationWindow]:
    """Ventanas visibles con titulo y dimensiones validas, en Windows y en macOS."""
    try:
        result = get_desktop_platform().list_windows(visible_only=True)
        if not result.ok:
            logger.debug("get_open_windows: %s", result.error)
            return []
        return [found for window in result.value or [] if (found := _to_application_window(window)) is not None]
    except Exception as exc:
        logger.debug("get_open_windows: %s", exc)
        return []


def _get_monitor_from_position(x: int, y: int) -> int:
    """Determina que monitor contiene la posicion dada."""
    try:
        from src.desktop.screen_manager import get_monitor_info
        
        for i in range(1, 5):  # Hasta 4 monitores
            monitor = get_monitor_info(i)
            if monitor:
                if (monitor.left <= x < monitor.right and 
                    monitor.top <= y < monitor.bottom):
                    return i
    except Exception as exc:
        logger.debug(f"No se pudo determinar monitor para posicion ({x}, {y}): {exc}")
    
    return 1


def get_focused_window() -> Optional[ApplicationWindow]:
    """Obtiene la ventana actualmente enfocada."""
    try:
        result = get_desktop_platform().get_foreground_window()
        return _to_application_window(result.value) if result.ok and result.value else None
    except Exception as exc:
        logger.debug("No se pudo obtener ventana enfocada: %s", exc)
        return None


def get_running_processes() -> List[str]:
    """Obtiene lista de procesos en ejecucion."""
    try:
        processes = []
        for proc in psutil.process_iter(['name']):
            try:
                processes.append(proc.info['name'].lower())
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return list(set(processes))  # Eliminar duplicados
    except Exception as exc:
        logger.debug("get_running_processes: %s", exc)
        return []


def get_system_resources() -> SystemResources:
    """Obtiene recursos del sistema con estado de salud."""
    try:
        stats = get_system_stats()
        battery = get_battery_info()
        
        # Calcular salud del sistema
        health = _calculate_system_health(
            stats['cpu'], 
            stats['ram_percent'], 
            stats['disk_percent']
        )
        
        return SystemResources(
            cpu_percent=stats['cpu'],
            ram_total_gb=stats['ram_total'],
            ram_used_percent=stats['ram_percent'],
            disk_free_gb=stats['disk_free'],
            disk_total_gb=stats['disk_total'],
            disk_used_percent=stats['disk_percent'],
            battery_percent=battery['percent'] if battery else None,
            battery_power_plugged=battery['power_plugged'] if battery else False,
            system_health=health,
            timestamp=time.time()
        )
    except Exception as exc:
        logger.debug("get_system_resources: %s", exc)
        # Devolver recursos por defecto
        return SystemResources(
            cpu_percent=0.0,
            ram_total_gb=0.0,
            ram_used_percent=0.0,
            disk_free_gb=0.0,
            disk_total_gb=0.0,
            disk_used_percent=0.0,
            battery_percent=None,
            battery_power_plugged=False,
            system_health=SystemHealth.GOOD,
            timestamp=time.time()
        )


def get_jarvis_system_context() -> str:
    """
    Empaqueta la informacion del sistema en un texto para el contexto
    de Jarvis (mantenido para compatibilidad).
    """
    try:
        resources = get_system_resources()
        windows = get_open_windows()
        focused_window = get_focused_window()
        
        # El programa y no el titulo: el titulo lo escribe quien hizo la pagina o el documento, y aqui
        # el modelo lo leeria como parte de sus instrucciones.
        programs = list(dict.fromkeys(window.process_name for window in windows))[:5]
        windows_str = ", ".join(programs) or "Ninguna ventana visible."
        
        return (
            "[CONTEXTO DEL SISTEMA]\n"
            f"- CPU: {resources.cpu_percent}%\n"
            f"- RAM en uso: {resources.ram_used_percent}% "
            f"(Total: {resources.ram_total_gb} GB)\n"
            f"- Espacio libre en disco: {resources.disk_free_gb} GB "
            f"(Total: {resources.disk_total_gb} GB)\n"
            f"- Salud del sistema: {resources.system_health.value}\n"
            f"- Ventanas abiertas: {windows_str}\n"
            f"- Ventana enfocada: {focused_window.process_name if focused_window else 'Ninguna'}\n"
        )
    except Exception as exc:
        logger.debug("get_jarvis_system_context: %s", exc)
        return "[CONTEXTO DEL SISTEMA] Error al obtener informaci\u00f3n del sistema."


def get_system_context() -> SystemContext:
    """
    Obtiene el contexto completo del sistema para planificacion.
    
    Returns:
        SystemContext con toda la informacion estructurada del sistema.
    """
    try:
        start_time = time.time()
        
        resources = get_system_resources()
        windows = get_open_windows()
        focused_window = get_focused_window()
        processes = get_running_processes()
        
        # Calcular uptime del sistema
        uptime = time.time() - psutil.boot_time()
        
        context = SystemContext(
            resources=resources,
            active_windows=windows,
            focused_window=focused_window,
            running_processes=processes,
            system_time=time.strftime("%Y-%m-%d %H:%M:%S"),
            uptime_seconds=uptime
        )
        
        logger.debug(f"Contexto del sistema obtenido en {time.time() - start_time:.3f}s")
        return context
        
    except Exception as exc:
        logger.debug("get_system_context: %s", exc)
        # Devolver contexto por defecto
        return SystemContext(
            resources=SystemResources(
                cpu_percent=0.0,
                ram_total_gb=0.0,
                ram_used_percent=0.0,
                disk_free_gb=0.0,
                disk_total_gb=0.0,
                disk_used_percent=0.0,
                battery_percent=None,
                battery_power_plugged=False,
                system_health=SystemHealth.GOOD,
                timestamp=time.time()
            ),
            active_windows=[],
            focused_window=None,
            running_processes=[],
            system_time=time.strftime("%Y-%m-%d %H:%M:%S"),
            uptime_seconds=0.0
        )


if __name__ == "__main__":
    # Mostrar contexto completo para depuracion
    logger.info("=== CONTEXTO COMPLETO DEL SISTEMA ===")
    context = get_system_context()
    logger.info(f"Recursos: {context.resources}")
    logger.info(f"Ventanas activas: {len(context.active_windows)}")
    logger.info(f"Procesos: {len(context.running_processes)}")
    logger.info(f"Uptime: {context.uptime_seconds:.0f} segundos")
    
    logger.info("\n=== FORMATO LEGACY ===")
    logger.info(get_jarvis_system_context())