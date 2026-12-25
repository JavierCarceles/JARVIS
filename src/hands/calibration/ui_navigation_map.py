# -*- coding: ascii -*-
"""
Mapa de navegacion de una aplicacion con coordenadas y caminos verificados.

Une la capa logica del explorador (`UIStateMap`: estados, transiciones,
camino desde la raiz) con la capa fisica (elementos interactivos de cada estado
con su caja) en un JSON por equipo y aplicacion, y permite USARLO y
COMPROBARLO:

- `build_navigation_map(result, ...)` -> dict JSON: estados con profundidad y
  camino desde la raiz, elementos con caja normalizada al area cliente y caja
  absoluta observada, transiciones con la evidencia del clic real (punto,
  elemento bajo el puntero, estado antes y despues).
- `save_navigation_map` / `load_navigation_map`: `data/ui_maps/<machine_id>/
  <app_key>.json` (escritura atomica). Las coordenadas dependen del equipo,
  del monitor y de la escala: no van al catalogo global.
- `UINavigator`: llega a un estado reproduciendo su camino desde la raiz con
  clics en las coordenadas GUARDADAS (recalculadas sobre el area cliente
  actual de la ventana), verificando antes de cada clic el elemento bajo el
  puntero y despues el estado alcanzado. Un paso que no llega al estado
  esperado se informa como fallo, nunca como exito.
- `verify_all_paths`: para cada estado, reinicia a la raiz y reproduce el
  camino; devuelve el informe por estado. Es la prueba de que el mapa sirve.

Lo guardado caduca: una caja solo se usa con el tamano y la escala de ventana con
que se tomo (`same_geometry`) y un tramo que deja de llevar a donde llevaba queda en
`invalid_edges` y no se usa hasta volver a verificarlo. `ui_map_validity.py` decide
que parte del mapa esta obsoleta y la pone al dia.

Escribir texto solo se permite con ``allow_text=True`` (aplicaciones propias de
prueba): la exploracion nunca escribe en aplicaciones del usuario.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.atomic_write import replace_file
from src.core.log import get_logger

logger = get_logger(__name__)

SCHEMA_VERSION = 1
# Parecido minimo (Jaccard de elementos visibles) para aceptar que un estado
# observado es el esperado cuando su huella exacta difiere (contenido que
# cambia, como la hora o un contador).
ESTADO_SIMILITUD_MINIMA = 0.9

# Origen de las coordenadas de cada clic del navegador.
# "live": la caja ACTUAL del elemento en el arbol de accesibilidad (localizado
# por su referencia logica); si no se encuentra, la guardada. Sirve para
# ejecutar ordenes aunque el contenido se haya movido (un contacto nuevo arriba
# desplaza la lista).
# "stored": solo la caja guardada en el mapa. Es la prueba de que las
# coordenadas guardadas sirven (`verify_all_paths`).
COORDS_LIVE = "live"
COORDS_STORED = "stored"

# Tolerancia (unidades de escritorio) al comparar el tamano del area cliente.
CLIENT_SIZE_TOLERANCE = 2.0

_MISSING_ELEMENT = "el elemento no esta en la interfaz actual ni tiene caja guardada valida para la ventana actual"
_OBSOLETE_BOX = "sin caja guardada valida para el tamano y la escala actuales de la ventana"
_TEXT_PERMISSION = "escribir texto requiere allow_text=True (en apps del usuario, solo con su permiso)"


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_maps_dir() -> Path:
    from src.core.config import get_project_root

    return Path(get_project_root()) / "data" / "ui_maps"


def map_path(app_key: str, machine_id: str, base_dir: Optional[Path] = None) -> Path:
    clave = "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(app_key).casefold()) or "app"
    equipo = "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(machine_id)) or "equipo"
    return Path(base_dir or default_maps_dir()) / equipo / ("%s.json" % clave)


# ============================================================================
# CONSTRUCCION Y PERSISTENCIA
# ============================================================================


def build_navigation_map(
    result: Any,
    app_key: str,
    machine_id: str,
    window: Any = None,
    display: Any = None,
    extra: Optional[Dict[str, Any]] = None,
    app_version: str = "",
) -> Dict[str, Any]:
    """JSON del mapa a partir de un `ExplorationResult` con capa fisica."""
    state_map = result.state_map
    environment = map_environment(window, display, app_version)
    physical = dict(getattr(result, "physical_states", {}) or {})
    states: Dict[str, Any] = {}
    for state_id, state in state_map.states.items():
        path = state_map.path_to(state_id)
        snapshot = physical.get(state_id) or {}
        states[state_id] = {
            "depth": int(state.depth),
            "path_from_root": (
                [
                    {
                        "from_state": t.from_state,
                        "action": t.action,
                        "element_key": str((t.evidence or {}).get("element_key", "")),
                        "element_ref": dict(t.element_ref),
                        "to_state": t.to_state,
                    }
                    for t in path
                ]
                if path is not None else None
            ),
            "reachable": path is not None,
            "visible_elements": list(state.visible_elements),
            "labels": list(snapshot.get("labels", []) or []),
            "selected": list(snapshot.get("selected", []) or []),
            "window_client": snapshot.get("window_client"),
            "geometry": {**environment, "client_size": _size_of(snapshot.get("window_client"))},
            "elements": list(snapshot.get("elements", []) or []),
        }
    transitions = [t.to_dict() for t in state_map.transitions]
    data: Dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "app_key": str(app_key),
        "machine_id": str(machine_id),
        "created_at": _ahora(),
        "root_state_id": state_map.root_state_id,
        "states": states,
        "transitions": transitions,
        "exploration": {
            "aborted": bool(result.aborted),
            "abort_reason": str(result.abort_reason or ""),
            "budget_exhausted": str(result.budget_exhausted or ""),
            "actions_performed": int(result.actions_performed),
            "elapsed_seconds": round(float(result.elapsed_seconds), 3),
            "resets": int(getattr(result, "resets", 0) or 0),
            "skipped_forbidden": list(result.skipped_forbidden),
            "no_effect": list(getattr(result, "no_effect", []) or []),
            "errors": list(result.errors),
        },
        "path_verification": None,
        "environment": environment,
        "invalid_edges": [],
    }
    if window is not None:
        data["window"] = {
            "client_bounds": _rect_list(getattr(window, "client_bounds", None)),
            "is_maximized": bool(getattr(window, "is_maximized", False)),
            "scale_factor": getattr(window, "scale_factor", None),
            "dpi": getattr(window, "dpi", None),
        }
    if display is not None:
        data["display"] = {
            "display_id": getattr(display, "display_id", None),
            "scale_factor": getattr(display, "scale_factor", None),
            "bounds": _rect_list(getattr(display, "bounds", None)),
        }
    if extra:
        data.update(extra)
    return data


def _size_of(client: Optional[List[float]]) -> Optional[List[float]]:
    return [client[2] - client[0], client[3] - client[1]] if client else None


def map_environment(window: Any, display: Any = None, app_version: str = "") -> Dict[str, Any]:
    """Entorno en que se toma o se usa un mapa; lo que no se sabe queda en ``None``."""
    client = _rect_list(getattr(window, "client_bounds", None))
    return {
        "app_version": str(app_version or "") or None,
        "display_id": getattr(display, "display_id", None) or getattr(window, "display_id", None),
        "scale_factor": getattr(window, "scale_factor", None),
        "dpi": getattr(window, "dpi", None),
        "client_size": _size_of(client),
    }


def same_value(saved: Any, current: Any) -> bool:
    """Igualdad de un dato del entorno; lo desconocido no cuenta como cambio."""
    if saved is None or current is None:
        return True
    if isinstance(saved, (list, tuple)):
        return all(abs(float(a) - float(b)) <= CLIENT_SIZE_TOLERANCE for a, b in zip(saved, current))
    if isinstance(saved, (int, float)):
        return abs(float(saved) - float(current)) < 1e-6
    return saved == current


def same_geometry(saved: Optional[Dict[str, Any]], current: Dict[str, Any]) -> bool:
    """Las cajas tomadas con el entorno ``saved`` valen con ``current``.

    El monitor no cuenta: las cajas son relativas a la ventana, y en otro monitor
    con la misma escala y el mismo tamano siguen valiendo.
    """
    saved = saved or {}
    return all(same_value(saved.get(key), current.get(key)) for key in ("scale_factor", "dpi", "client_size"))


def _rect_list(rect: Any) -> Optional[List[float]]:
    if rect is None:
        return None
    try:
        return [float(rect.left), float(rect.top), float(rect.right), float(rect.bottom)]
    except AttributeError:
        return None


def save_navigation_map(data: Dict[str, Any], path: Optional[Path] = None, base_dir: Optional[Path] = None) -> Path:
    """Escribe el mapa de forma atomica (temporal + reemplazo)."""
    destino = Path(path) if path is not None else map_path(data["app_key"], data["machine_id"], base_dir)
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ui_map_", suffix=".json", dir=str(destino.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=True, indent=2, sort_keys=True)
        replace_file(tmp, destino)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return destino


def load_navigation_map(app_key: str, machine_id: str, base_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    path = map_path(app_key, machine_id, base_dir)
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        current = isinstance(data, dict) and int(data.get("schema", 0) or 0) == SCHEMA_VERSION
    except (OSError, ValueError, TypeError) as exc:
        # Un mapa ilegible es como no tenerlo: la accion pide calibrar a fondo otra vez.
        logger.warning("Mapa navegable ilegible (%s): %s", path.name, exc)
        return None
    return data if current else None


def merge_navigation_map(previous: Dict[str, Any], partial: Dict[str, Any]) -> int:
    """Anade a ``previous`` las pantallas que solo ha visto una exploracion a medias; cuantas eran.

    Solo si las dos parten de la misma pantalla inicial: los caminos salen de ella.
    """
    known = previous.get("states") or {}
    if partial.get("root_state_id") != previous.get("root_state_id"):
        return 0
    added = {state_id: state for state_id, state in partial["states"].items() if state_id not in known}
    known.update(added)
    previous["transitions"] = list(previous.get("transitions") or []) + [
        transition for transition in partial["transitions"] if transition["to_state"] in added]
    return len(added)


def find_elements(data: Dict[str, Any], text: str) -> List[Dict[str, Any]]:
    """Elementos cuyo nombre o identificador contiene ``text`` (sin mayusculas,
    acentos ni puntuacion), con el estado donde estan y su profundidad."""
    from src.hands.calibration.ui_exploration import _normalize_text

    buscado = _normalize_text(text)
    encontrados: List[Dict[str, Any]] = []
    if not buscado:
        return encontrados
    for state_id, state in (data.get("states") or {}).items():
        for element in state.get("elements") or []:
            etiqueta = _normalize_text("%s %s" % (element.get("name", ""), element.get("identifier", "")))
            if buscado in etiqueta:
                encontrados.append({"state_id": state_id, "depth": state.get("depth"), "element": element})
    encontrados.sort(key=lambda e: (e["depth"] if e["depth"] is not None else 99))
    return encontrados


# ============================================================================
# NAVEGACION VERIFICADA
# ============================================================================


class RootStateMismatch(RuntimeError):
    """Tras reiniciar, la aplicacion no esta en el estado raiz del mapa."""


@dataclass
class StepEvidence:
    """Evidencia de un paso (clic) al recorrer un camino."""

    index: int
    element_key: str
    expected_from: str
    observed_from: str
    expected_to: str
    observed_to: str = ""
    click_point: Optional[List[float]] = None
    pointer_ok: bool = False
    element_under_pointer_ok: Optional[bool] = None
    reached: bool = False
    similarity: Optional[float] = None
    reason: str = ""
    # "live" (caja actual del elemento) o "stored" (caja guardada en el mapa).
    coordinate_source: str = ""
    # El punto del clic esta dentro de la caja ACTUAL del elemento buscado
    # (localizado en el arbol por su referencia logica). None: el elemento no
    # se localizo en el arbol actual y la identidad solo se comprueba despues
    # por el estado alcanzado.
    identity_ok: Optional[bool] = None
    # Distancia entre el centro guardado y el actual (px) cuando ambos existen.
    stored_offset_px: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class NavigationOutcome:
    """Resultado de ir a un estado o de actuar sobre un elemento."""

    ok: bool
    target_state: str
    steps: List[StepEvidence] = field(default_factory=list)
    reason: str = ""
    seconds: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "target_state": self.target_state,
            "steps": [s.to_dict() for s in self.steps],
            "reason": self.reason,
            "seconds": round(self.seconds, 3),
        }


class UINavigator:
    """Usa un mapa guardado para llegar a estados y actuar, verificando cada paso.

    Argumentos:
        explorer: `DeepUIExplorer` configurado con el adaptador, la politica
            y la misma observacion que creo el mapa (la huella de estado debe
            calcularse igual). Su ``reset_root`` reinicia la app propia.
        data: mapa cargado (`build_navigation_map`/`load_navigation_map`).
        window_id, pid: ventana principal actual de la aplicacion.
        coordinates: ``COORDS_LIVE`` (por defecto) o ``COORDS_STORED``.
    """

    def __init__(
        self,
        explorer: Any,
        data: Dict[str, Any],
        window_id: int,
        pid: Optional[int],
        coordinates: str = COORDS_LIVE,
    ) -> None:
        if coordinates not in (COORDS_LIVE, COORDS_STORED):
            raise ValueError("coordinates debe ser 'live' o 'stored'")
        self.explorer = explorer
        self.data = data
        self.coordinates = coordinates
        explorer._main_window_id = int(window_id)
        explorer._pid = int(pid) if pid else None

    # ---------------------------------------------------------------- estado

    def observe(self) -> Any:
        return self.explorer._observe()

    def _state(self, state_id: str) -> Dict[str, Any]:
        state = (self.data.get("states") or {}).get(state_id)
        if state is None:
            raise KeyError("estado desconocido en el mapa: %s" % state_id)
        return state

    def matches_state(
        self, observed: Any, state_id: str, from_state_id: Optional[str] = None
    ) -> Tuple[bool, float]:
        """El estado observado es ``state_id``.

        Huella exacta, o bien (contenido que cambia, como mensajes nuevos o
        la hora) las etiquetas ``identificador|nombre`` que DISTINGUEN el
        estado esperado del anterior (``from_state_id``) estan presentes en
        al menos ESTADO_SIMILITUD_MINIMA. Asi "Chat con Lucia" no pasa por
        "Chat con Manolito" aunque la estructura sea identica. Si ademas esta
        elegido el mismo apartado, basta con SAME_PLACE_SIMILARITY.
        """
        from src.hands.calibration.ui_exploration import SAME_PLACE_SIMILARITY

        if observed.state_id == state_id:
            return True, 1.0
        esperadas = set(self._state(state_id).get("labels") or [])
        if not esperadas:
            return False, 0.0
        if from_state_id and from_state_id in (self.data.get("states") or {}):
            anteriores = set(self._state(from_state_id).get("labels") or [])
            distintivas = esperadas - anteriores
            if distintivas:
                esperadas = distintivas
        vistas = self.explorer.state_labels(observed)
        parecido = float(len(esperadas & vistas)) / float(len(esperadas))
        elegidos = set(self._state(state_id).get("selected") or [])
        mismo_apartado = bool(elegidos) and elegidos == self.explorer.selected_keys(observed)
        return parecido >= (SAME_PLACE_SIMILARITY if mismo_apartado else ESTADO_SIMILITUD_MINIMA), parecido

    def reset_to_root(self) -> Any:
        """Reinicia la aplicacion propia y comprueba que esta en la raiz."""
        from src.hands.calibration.ui_exploration import LOADING_PATIENCE

        explorer = self.explorer
        if explorer.reset_root is None:
            raise RuntimeError("sin reset_root no se puede volver a la raiz de forma verificable")
        outcome = explorer.reset_root()
        if not outcome:
            raise RuntimeError("no se pudo reiniciar la aplicacion")
        window_id, pid = outcome
        explorer._main_window_id = int(window_id)
        explorer._pid = int(pid) if pid else None
        # Recien abierta puede estar cargando todavia.
        deadline = time.monotonic() + LOADING_PATIENCE * float(explorer.budget.settle_timeout)
        observed = self.observe()
        while not self.matches_state(observed, self.data["root_state_id"])[0]:
            if time.monotonic() >= deadline:
                raise RootStateMismatch("tras reiniciar, la aplicacion no esta en el estado raiz del mapa")
            observed = self.observe()
        return observed

    # ---------------------------------------------------------------- clic

    def stored_boxes_valid(self, state_id: str) -> bool:
        """Las cajas guardadas de un estado valen para la ventana tal como esta ahora."""
        window = self.explorer.adapter.get_window(int(self.explorer._main_window_id))
        return not window.ok or same_geometry(self._state(state_id).get("geometry"), map_environment(window.value))

    def _client_rect(self) -> Optional[Tuple[float, float, float, float]]:
        window = self.explorer.adapter.get_window(int(self.explorer._main_window_id))
        if not window.ok or window.value is None:
            return None
        rect = window.value.client_bounds or window.value.frame_bounds or window.value.bounds
        if rect is None:
            return None
        return float(rect.left), float(rect.top), float(rect.right), float(rect.bottom)

    def _element(self, state_id: str, element_key: str) -> Dict[str, Any]:
        for element in self._state(state_id).get("elements") or []:
            if element.get("key") == element_key:
                return element
        raise KeyError("el elemento %s no esta en el estado %s del mapa" % (element_key, state_id))

    def _stored_box_now(
        self, state_id: str, element: Dict[str, Any]
    ) -> Optional[Tuple[float, float, float, float]]:
        """Caja guardada (normalizada al area cliente) llevada a la ventana actual.

        ``None`` si no hay o si se tomo con otro tamano o escala de ventana.
        """
        norm = element.get("box_client_norm")
        client = self._client_rect()
        if not norm or client is None or not self.stored_boxes_valid(state_id):
            return None
        cl, ct, cr, cb = client
        width, height = cr - cl, cb - ct
        return (cl + norm[0] * width, ct + norm[1] * height, cl + norm[2] * width, ct + norm[3] * height)

    @staticmethod
    def _element_ref(element: Dict[str, Any]) -> Dict[str, Any]:
        """Referencia logica del elemento guardado (la misma que usa el explorador)."""
        return {
            "identifier": element.get("identifier") or "",
            "name": element.get("name") or "",
            "native_role": element.get("native_role") or "",
            "parent_name": element.get("parent_name") or "",
            "depth": element.get("tree_depth"),
        }

    def _live_box(self, element: Dict[str, Any], observed: Any) -> Optional[Tuple[float, float, float, float]]:
        """Caja actual del elemento en el arbol observado, o None si no se localiza
        de forma unica, no es visible o no tiene caja."""
        ref = self._element_ref(element)
        if ref.get("depth") is None:
            ref.pop("depth")
        node = self.explorer._locate(observed, ref)
        if node is None or not node.visible or node.offscreen:
            return None
        box = node.bbox
        if box is None or not box.is_valid():
            return None
        return float(box.left), float(box.top), float(box.right), float(box.bottom)

    def _is_at(self, element: Dict[str, Any], observed: Any, x: float, y: float) -> bool:
        """En ese punto hay un elemento como el guardado (se repite y no se sabe cual de ellos es)."""
        ref = self._element_ref(element)
        return any(
            self.explorer._matches(node, ref, tree) and (not ref["name"] or node.name == ref["name"])
            and node.bbox is not None and node.bbox.left <= x < node.bbox.right and node.bbox.top <= y < node.bbox.bottom
            for tree in observed.trees.values() for node in tree.nodes
        )

    def click_stored(
        self,
        state_id: str,
        element_key: str,
        step: Optional[StepEvidence] = None,
        observed: Any = None,
    ) -> StepEvidence:
        """Clic sobre un elemento del mapa, verificado antes de pulsar.

        Antes del clic: primer plano propio, el punto cae dentro de la caja
        ACTUAL del elemento (o, si hay varios iguales, dentro de la de uno de
        ellos; si no, la coordenada guardada ya no le corresponde y no se
        pulsa), y `PointerVerifier`
        comprueba posicion real, ventana y elemento bajo el puntero.
        ``observed``: observacion actual (evita leer el arbol otra vez).
        """
        from src.hands.calibration.coordinate_spaces import CoordinateSpace, SpaceBox, SpacePoint

        evidence = step or StepEvidence(0, element_key, state_id, "", "")
        element = self._element(state_id, element_key)
        explorer = self.explorer
        if not explorer._foreground_is_own():
            evidence.reason = "la ventana no esta en primer plano: no se hace clic"
            return evidence
        current = observed if observed is not None else explorer._observe_once()
        live = self._live_box(element, current)
        stored = self._stored_box_now(state_id, element)
        if self.coordinates == COORDS_LIVE and live is not None:
            box, evidence.coordinate_source = live, COORDS_LIVE
        elif stored is not None:
            box, evidence.coordinate_source = stored, COORDS_STORED
        else:
            evidence.reason = _MISSING_ELEMENT if self.coordinates == COORDS_LIVE else _OBSOLETE_BOX
            return evidence
        x, y = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
        if live is None and not self._is_at(element, current, x, y):
            # La caja guardada ya no es suya: pulsarla abriria lo que ocupe ahora ese sitio.
            evidence.reason = _MISSING_ELEMENT
            return evidence
        evidence.click_point = [round(x, 1), round(y, 1)]
        if live is not None and stored is not None:
            dx = (live[0] + live[2]) / 2.0 - (stored[0] + stored[2]) / 2.0
            dy = (live[1] + live[3]) / 2.0 - (stored[1] + stored[3]) / 2.0
            evidence.stored_offset_px = round((dx * dx + dy * dy) ** 0.5, 1)
        if live is not None:
            evidence.identity_ok = bool(live[0] <= x < live[2] and live[1] <= y < live[3])
            if not evidence.identity_ok:
                evidence.reason = (
                    "las coordenadas guardadas ya no corresponden a %r (el elemento esta ahora en otra posicion): "
                    "no se hace clic" % (element.get("name") or element.get("identifier"))
                )
                return evidence
        space = CoordinateSpace.from_value(getattr(explorer.adapter, "desktop_space", "DESKTOP_PIXELS"))
        verification = explorer._verifier().move_and_verify(
            SpacePoint(x, y, space), int(explorer._main_window_id), expected_pid=explorer._pid,
            expected_box=SpaceBox(box[0], box[1], box[2], box[3], space),
        )
        evidence.pointer_ok = bool(getattr(verification, "ok", False))
        evidence.element_under_pointer_ok = getattr(verification, "element_ok", None)
        if not evidence.pointer_ok:
            evidence.reason = "coordenadas guardadas no verificadas: %s" % getattr(verification, "reason", "")
            return evidence
        clicked = explorer.adapter.click()
        if not clicked.ok:
            evidence.pointer_ok = False
            evidence.reason = "el clic fallo: %s" % clicked.error
        return evidence

    # ------------------------------------------------------- tramos invalidados

    @staticmethod
    def _edge_id(edge: Dict[str, Any]) -> Tuple[str, str]:
        return str(edge.get("from_state")), str(edge.get("element_key"))

    def _invalid_edges(self) -> List[Dict[str, Any]]:
        return self.data.setdefault("invalid_edges", [])

    def _broken_edge(self, path: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        broken = {self._edge_id(edge) for edge in self._invalid_edges()}
        return next((edge for edge in path if self._edge_id(edge) in broken), None)

    def _invalidate(self, edge: Dict[str, Any], reason: str) -> None:
        if self._broken_edge([edge]) is None:
            self._invalid_edges().append({
                "from_state": edge.get("from_state"), "element_key": edge.get("element_key"),
                "to_state": edge.get("to_state"), "reason": reason, "at": _ahora(),
            })
            logger.info("[MAPA] tramo invalidado: %s", reason)

    def _revalidate(self, path: List[Dict[str, Any]]) -> None:
        verified = {self._edge_id(edge) for edge in path}
        self.data["invalid_edges"] = [e for e in self._invalid_edges() if self._edge_id(e) not in verified]

    # -------------------------------------------------------------- recorrido

    def go_to(self, state_id: str, from_root: bool = True, revalidate: bool = False) -> NavigationOutcome:
        """Llega a ``state_id`` por su camino desde la raiz, paso a paso.

        Un camino con un tramo invalidado no se intenta, salvo con ``revalidate``:
        si vuelve a llegar, el tramo queda verificado de nuevo.
        """
        started = time.monotonic()
        steps: List[StepEvidence] = []

        def outcome(reason: str = "") -> NavigationOutcome:
            return NavigationOutcome(not reason, state_id, steps, reason, time.monotonic() - started)

        path = self._state(state_id).get("path_from_root")
        if path is None:
            return outcome("estado sin camino verificado desde la raiz")
        broken = None if revalidate else self._broken_edge(path)
        if broken is not None:
            return outcome("camino invalidado en %r: hay que volver a verificarlo" % broken.get("element_key"))
        try:
            current = self.reset_to_root() if from_root else self.observe()
        except RuntimeError as exc:
            return outcome(str(exc))
        for index, edge in enumerate(path):
            step = StepEvidence(
                index=index, element_key=str(edge.get("element_key", "")),
                expected_from=str(edge["from_state"]), observed_from=current.state_id,
                expected_to=str(edge["to_state"]),
            )
            steps.append(step)
            # Con from_root la raiz ya se comprobo al reiniciar; en los pasos
            # siguientes el estado de partida es el que acaba de verificar el
            # paso anterior (por sus etiquetas distintivas).
            if index == 0 and not from_root and not self.matches_state(current, step.expected_from)[0]:
                step.reason = "antes del clic la aplicacion no estaba en el estado esperado"
                return outcome(step.reason)
            current = self._take_step(step, edge, current)
            if current is None:
                return outcome(step.reason)
        self._revalidate(path)
        return outcome()

    def _take_step(self, step: StepEvidence, edge: Dict[str, Any], current: Any) -> Any:
        """Un clic del camino; devuelve lo observado o ``None`` si no llego."""
        self.click_stored(step.expected_from, step.element_key, step, observed=current)
        if not step.pointer_ok:
            if step.reason == _MISSING_ELEMENT:
                self._invalidate(edge, step.reason)
            return None
        observed = self.observe()
        step.observed_to = observed.state_id
        step.reached, step.similarity = self.matches_state(observed, step.expected_to, step.expected_from)
        if not step.reached:
            step.reason = "despues del clic la aplicacion no llego al estado esperado"
            self._invalidate(edge, step.reason)
            return None
        return observed

    def type_into(self, state_id: str, element_key: str, text: str, allow_text: bool = False) -> StepEvidence:
        """Clic en un campo guardado y escritura. Solo aplicaciones propias de prueba."""
        if not allow_text:
            raise PermissionError(_TEXT_PERMISSION)
        step = self.click_stored(state_id, element_key)
        if not step.pointer_ok:
            return step
        typed = self.explorer.adapter.type_text(str(text))
        if not typed.ok:
            step.pointer_ok = False
            step.reason = "no se pudo escribir: %s" % typed.error
        return step

    def type_in_node(self, node: Any, text: str, allow_text: bool = False) -> StepEvidence:
        """Sustituye el contenido de un campo del arbol actual, con el permiso del usuario.

        El clic se verifica antes de pulsar. ``pointer_ok`` es False si no se
        llego a escribir.
        """
        from src.hands.calibration.ui_exploration import ACTION_ACTIVATE, ExplorationAbort

        if not allow_text:
            raise PermissionError(_TEXT_PERMISSION)
        explorer = self.explorer
        step = StepEvidence(0, explorer.element_key(node), "", "", "", coordinate_source=COORDS_LIVE)
        try:
            explorer._click_node(node, ACTION_ACTIVATE, int(node.window_id or explorer._main_window_id))
        except ExplorationAbort as exc:
            step.reason = str(exc)
            return step
        step.click_point = list(explorer._last_evidence.get("click_point") or [])
        adapter = explorer.adapter
        for write in (lambda: adapter.press_keys(["primary_modifier", "a"]), lambda: adapter.type_text(str(text))):
            written = write()
            if not written.ok:
                step.reason = "no se pudo escribir: %s" % written.error
                return step
        step.pointer_ok = True
        return step


def verify_all_paths(
    navigator: UINavigator, data: Optional[Dict[str, Any]] = None, keep_going: Callable[[], bool] = lambda: True
) -> Dict[str, Any]:
    """Reproduce el camino de cada estado desde la raiz con las coordenadas
    GUARDADAS (prueba de que el mapa sirve) y anota el resultado en el mapa.

    Cada camino reinicia la aplicacion: ``keep_going`` se consulta antes de cada
    uno y, si dice que no, los que faltan quedan como ``pending``.
    """
    data = data if data is not None else navigator.data
    report: Dict[str, Any] = {
        "checked_at": _ahora(), "coordinates": COORDS_STORED, "states": {}, "ok": 0, "failed": 0, "pending": 0,
    }
    previous = navigator.coordinates
    navigator.coordinates = COORDS_STORED
    try:
        for state_id, state in (data.get("states") or {}).items():
            if state_id == data.get("root_state_id"):
                continue
            if not keep_going():
                report["pending"] += 1
                continue
            outcome = navigator.go_to(state_id, revalidate=True)
            report["states"][state_id] = outcome.to_dict()
            if outcome.ok:
                report["ok"] += 1
            else:
                report["failed"] += 1
    finally:
        navigator.coordinates = previous
    data["path_verification"] = report
    return report


__all__ = [
    "SCHEMA_VERSION",
    "COORDS_LIVE",
    "COORDS_STORED",
    "build_navigation_map",
    "save_navigation_map",
    "load_navigation_map",
    "merge_navigation_map",
    "map_path",
    "default_maps_dir",
    "find_elements",
    "map_environment",
    "same_geometry",
    "same_value",
    "RootStateMismatch",
    "StepEvidence",
    "NavigationOutcome",
    "UINavigator",
    "verify_all_paths",
]
