"""
Perfil de uso de las aplicaciones: cuales se usan mas, cuando y hace cuanto (18.9).

Sirve para reconocer mejor el nombre de lo que mas se usa y para proponerlo
antes; nunca abre nada. Dos fuentes:

- lo que se le pide a JARVIS que abra y se abre de verdad, salvo que el
  usuario haya parado el perfil;
- el tiempo que cada aplicacion conocida pasa en primer plano, SOLO si el
  usuario lo activa. Entonces se mira cada pocos segundos que aplicacion del
  catalogo esta delante; lo que no esta en el catalogo no se anota.

Se guardan sumas por aplicacion (veces, segundos, horas del dia, dias de la
semana y fechas de uso) con su identificador del catalogo. Nunca titulos de
ventana, documentos, rutas, direcciones ni procesos. El fichero es de este
equipo y no se sube a git; el usuario puede consultarlo y borrarlo.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.atomic_write import set_aside_unreadable, write_text_atomic
from src.core.config import get_project_root
from src.core.log import get_logger

logger = get_logger(__name__)

SCHEMA_VERSION = 1
# Sin estas muestras no hay preferencia: ni una apertura suelta ni un dia largo lo son.
MIN_LAUNCHES, MIN_DAYS = 3, 2
RETENTION_DAYS = 90
HALF_LIFE_DAYS = 14.0
# Una sesion olvidada en primer plano no cuenta mas que esto en un dia.
MAX_SECONDS_PER_DAY = 4 * 3600
POLL_SECONDS = 5.0
# Sondeos entre guardados mientras se mide: si JARVIS se cierra de golpe se pierden como mucho cinco minutos.
POLLS_PER_SAVE = 60


def _new_entry() -> Dict[str, Any]:
    return {"launch_count": 0, "foreground_seconds": 0.0, "first_used_at": None, "last_used_at": None,
            "hours": {}, "weekdays": {}, "days": {}}


class ApplicationUsageProfile:
    """Sumas de uso por aplicacion, guardadas en un fichero local."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self._clock = clock
        self._lock = threading.RLock()
        self._dirty = False
        self._can_save = True
        self._tracking = False
        self._paused = False  # el usuario ha pedido parar: no se anota nada
        self._apps: Dict[str, Dict[str, Any]] = {}
        self._load()

    # ------------------------------------------------------------------
    # Fichero
    # ------------------------------------------------------------------

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data["schema_version"] != SCHEMA_VERSION:
                raise ValueError("version %s" % data["schema_version"])
            self._apps = {str(key): {**_new_entry(), **dict(value)} for key, value in data["apps"].items()}
            self._forget_old()
            self._tracking, self._paused = bool(data["tracking_enabled"]), bool(data.get("paused", False))
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            self._apps = {}
            self._can_save = set_aside_unreadable(self.path, exc)

    def flush(self) -> bool:
        """Guarda el perfil si ha cambiado. Con el cerrojo cogido: lo llaman el bucle de voz y el hilo que mide."""
        with self._lock:
            if not self._dirty or not self._can_save:
                return False
            data = {"schema_version": SCHEMA_VERSION, "tracking_enabled": self._tracking, "paused": self._paused,
                    "apps": self._apps}
            try:
                write_text_atomic(self.path, json.dumps(data, ensure_ascii=False, indent=2))
            except OSError as exc:
                logger.warning("No se pudo guardar el perfil de uso: %s", exc)
                return False
            self._dirty = False
            return True

    def _forget_old(self) -> None:
        """Quita lo que lleva mas de ``RETENTION_DAYS`` dias sin usarse."""
        limit = (self._today() - timedelta(days=RETENTION_DAYS)).isoformat()
        for key in list(self._apps):
            days = {day: seconds for day, seconds in self._apps[key]["days"].items() if day >= limit}
            if len(days) != len(self._apps[key]["days"]):
                self._apps[key]["days"] = days
                self._dirty = True
            if not days:
                del self._apps[key]
                self._dirty = True

    # ------------------------------------------------------------------
    # Control del usuario
    # ------------------------------------------------------------------

    @property
    def tracking_enabled(self) -> bool:
        """True si el usuario ha aceptado que se mida el tiempo en primer plano."""
        return self._tracking

    def set_tracking(self, enabled: bool) -> None:
        """Activa o para el perfil. Parado no anota nada: tampoco lo que se le pide a JARVIS que abra."""
        with self._lock:
            self._tracking = bool(enabled)
            self._paused = not enabled
            self._dirty = True
        self.flush()

    def clear(self) -> int:
        """Borra todo lo anotado; devuelve cuantas aplicaciones habia. No cambia si se mide o no."""
        with self._lock:
            count = len(self._apps)
            self._apps.clear()
            self._dirty = True
            self._can_save = True  # aunque el fichero no se pudiera leer: lo que tiene es lo que se quiere borrar
        self.flush()
        for aside in self.path.parent.glob(self.path.name + ".corrupto-*"):
            try:
                aside.unlink()
            except OSError as exc:
                logger.warning("No se pudo borrar %s: %s", aside.name, exc)
        return count

    # ------------------------------------------------------------------
    # Anotar
    # ------------------------------------------------------------------

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self._clock())

    def _today(self) -> date:
        return self._now().date()

    def _touch(self, app_id: str, seconds: float) -> Dict[str, Any]:
        """Anota un uso ahora mismo y devuelve la entrada de la aplicacion."""
        now = self._now()
        entry = self._apps.setdefault(app_id, _new_entry())
        entry["first_used_at"] = entry["first_used_at"] or now.isoformat(timespec="seconds")
        entry["last_used_at"] = now.isoformat(timespec="seconds")
        day = now.date().isoformat()
        used = float(entry["days"].get(day, 0.0))
        added = min(seconds, max(0.0, MAX_SECONDS_PER_DAY - used))
        entry["days"][day] = used + added
        entry["foreground_seconds"] = float(entry["foreground_seconds"]) + added
        self._dirty = True
        return entry

    def record_launch(self, app_id: str) -> None:
        """Una apertura pedida a JARVIS que ha salido bien."""
        if not app_id or self._paused:
            return
        with self._lock:
            entry = self._touch(app_id, 0.0)
            entry["launch_count"] = int(entry["launch_count"]) + 1
            now = self._now()
            for name, value in (("hours", str(now.hour)), ("weekdays", str(now.weekday()))):
                entry[name][value] = int(entry[name].get(value, 0)) + 1

    def record_foreground(self, app_id: str, seconds: float) -> None:
        """Segundos seguidos en primer plano. Sin permiso del usuario no se anota nada."""
        if not self._tracking or not app_id or seconds <= 0:
            return
        with self._lock:
            self._touch(app_id, float(seconds))

    # ------------------------------------------------------------------
    # Consultar
    # ------------------------------------------------------------------

    def priority(self, app_id: str, hour: Optional[int] = None) -> Optional[float]:
        """Cuanto se usa una aplicacion, de 0 a 1; None si no hay muestras para decirlo.

        Pesan los dias distintos en que se ha usado, lo reciente (la mitad cada
        ``HALF_LIFE_DAYS`` dias) y, si se da ``hour``, que se use a esa hora.
        """
        with self._lock:
            entry = self._apps.get(app_id)
            if entry is None:
                return None
            days, launches = entry["days"], int(entry["launch_count"])
            enough = launches >= MIN_LAUNCHES or float(entry["foreground_seconds"]) >= 1800
            if len(days) < MIN_DAYS or not enough:
                return None
            today = self._today()
            recent = sum(0.5 ** ((today - date.fromisoformat(day)).days / HALF_LIFE_DAYS) for day in days)
            score = min(1.0, recent / 10.0)
            if hour is not None and launches:
                near = sum(int(entry["hours"].get(str(value % 24), 0)) for value in (hour - 1, hour, hour + 1))
                score = 0.8 * score + 0.2 * min(1.0, near / launches)
            return max(0.0, min(1.0, score))

    def ranked(self, limit: int = 5, hour: Optional[int] = None) -> List[Tuple[str, float]]:
        """Las aplicaciones mas usadas, con su prioridad; solo las que tienen muestras."""
        scored = [(app_id, self.priority(app_id, hour)) for app_id in list(self._apps)]
        known = [(app_id, score) for app_id, score in scored if score is not None]
        return sorted(known, key=lambda item: (-item[1], item[0]))[:max(0, limit)]

    def weights(self) -> Dict[str, float]:
        """Identificador -> prioridad de lo que tiene muestras, para el vocabulario del oido."""
        return dict(self.ranked(limit=len(self._apps)))


class ForegroundObserver:
    """Mide cuanto tiempo pasa delante cada aplicacion del catalogo, si el usuario lo ha activado."""

    def __init__(self, profile: ApplicationUsageProfile, desktop: Any, identify: Callable[[str], Optional[str]],
                 clock: Callable[[], float] = time.monotonic) -> None:
        """``identify`` da el identificador del catalogo de un programa, o None si no esta en el."""
        self._profile = profile
        self._desktop = desktop
        self._identify = identify
        self._clock = clock
        self._previous: Optional[str] = None
        self._since = 0.0
        self._stop = threading.Event()

    def tick(self) -> None:
        """Un sondeo: suma el tiempo solo si la misma aplicacion estaba delante en el anterior."""
        now = self._clock()
        current = self._current_application() if self._profile.tracking_enabled else None
        # Con el equipo suspendido el hueco es enorme: no se cuenta.
        if current is not None and current == self._previous and now - self._since <= 3 * POLL_SECONDS:
            self._profile.record_foreground(current, now - self._since)
        self._previous, self._since = current, now

    def _current_application(self) -> Optional[str]:
        try:
            result = self._desktop.get_foreground_window()
        except Exception as exc:
            logger.debug("No se pudo leer la ventana en primer plano: %s", exc)
            return None
        window = result.value if getattr(result, "ok", False) else None
        # En macOS el nombre del programa va aparte (la identidad es el bundle id); en Windows es el ejecutable.
        owner = (getattr(window, "extra", None) or {}).get("owner_name")
        identity = str(owner or getattr(window, "app_identity", "") or "")
        return self._identify(identity) if identity else None

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=self._loop, name="jarvis-perfil-de-uso", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        warned, polls = False, 0
        while not self._stop.wait(POLL_SECONDS):
            polls += 1
            try:
                self.tick()
                if polls % POLLS_PER_SAVE == 0:
                    self._profile.flush()
            except Exception:
                # Un sondeo que falla no para los siguientes; se avisa solo del primero.
                if not warned:
                    logger.exception("Fallo un sondeo del perfil de uso")
                warned = True


_profile: Optional[ApplicationUsageProfile] = None
_profile_lock = threading.Lock()


def get_usage_profile() -> ApplicationUsageProfile:
    """Perfil de uso de este equipo."""
    global _profile
    with _profile_lock:
        if _profile is None:
            _profile = ApplicationUsageProfile(get_project_root() / "data" / "application_usage.json")
        return _profile


__all__ = ["ApplicationUsageProfile", "ForegroundObserver", "get_usage_profile"]
