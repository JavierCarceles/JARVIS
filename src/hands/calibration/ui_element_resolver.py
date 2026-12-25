# -*- coding: ascii -*-
"""
Localiza en vivo el elemento de una aplicacion que pide el usuario (3.8.6.16.2).

El contenido de una aplicacion cambia despues de calibrarla (un contacto nuevo, un
chat que sube al primer puesto), asi que el mapa dice DONDE mirar y el arbol de
accesibilidad actual dice QUE hay. ``LiveElementResolver.resolve(texto)``:

1. Busca el texto en la interfaz actual (sin tildes ni mayusculas; tambien por su
   equivalente habitual en espanol o ingles: "ajustes" encuentra "Settings").
2. Si no esta, va con ``UINavigator.go_to`` a los estados del mapa donde aparece
   ese elemento o, si es contenido nuevo, a los que tienen listas, y vuelve a
   buscar en vivo.
3. Si la aplicacion tiene buscador propio lo usa, pero solo con permiso explicito
   para escribir (``allow_search_text``); sin el, lo dice en el resultado.

Nunca elige en silencio: con varios candidatos devuelve ``ambiguous`` y la
pregunta de aclaracion; ``resolve(texto, choice=2)`` recoge la respuesta. Solo
localiza: no pulsa el elemento encontrado.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.core.log import get_logger
from src.desktop.accessibility_model import AccessibilityNode, AccessibilityTree
from src.hands.calibration.ui_exploration import (
    NAVIGATION_ROLES,
    _contains_term,
    _normalize_text,
    element_reference,
)
from src.hands.calibration.ui_navigation_map import UINavigator, find_elements

logger = get_logger(__name__)

STATUS_FOUND = "found"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_NOT_FOUND = "not_found"

# Nombres habituales de lo mismo en espanol y en ingles (ya normalizados).
EQUIVALENT_LABELS: Tuple[frozenset, ...] = tuple(frozenset(group) for group in (
    ("ajustes", "configuracion", "preferencias", "opciones", "settings", "preferences", "options"),
    ("archivo", "fichero", "file"),
    ("editar", "edicion", "edit"),
    ("ver", "vista", "view"),
    ("ayuda", "help"),
    ("buscar", "busqueda", "search"),
    ("inicio", "home"),
    ("perfil", "profile"),
    ("cuenta", "account"),
    ("chats", "conversaciones", "mensajes", "messages", "conversations"),
    ("llamadas", "calls"),
    ("contactos", "contacts"),
    ("descargas", "downloads"),
    ("historial", "history"),
    ("favoritos", "marcadores", "favorites", "favourites", "bookmarks"),
    ("notificaciones", "avisos", "notifications"),
    ("herramientas", "tools"),
    ("biblioteca", "library"),
    ("atras", "volver", "back"),
))

SEARCH_FIELD_ROLES = frozenset({"Edit", "ComboBox", "AXTextField", "AXSearchField", "AXComboBox"})
SEARCH_FIELD_LABELS = ("buscar", "busqueda", "filtrar", "search", "find", "filter")


@dataclass
class ElementResolution:
    """Resultado de buscar un elemento: que es, donde esta ahora y como se llego."""

    status: str
    query: str
    element_ref: Dict[str, Any] = field(default_factory=dict)
    bbox: Optional[List[float]] = None
    window_id: Optional[int] = None
    # Pasos de navegacion con su evidencia (``StepEvidence``), si hubo que moverse.
    steps: List[Dict[str, Any]] = field(default_factory=list)
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    question: str = ""
    reason: str = ""
    # La aplicacion tiene buscador y no hay permiso para escribir en el.
    needs_text_permission: bool = False

    @property
    def found(self) -> bool:
        return self.status == STATUS_FOUND

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


def equivalent_labels(normalized_text: str) -> List[str]:
    """Otros nombres habituales de ``normalized_text`` (sin incluirlo)."""
    for group in EQUIVALENT_LABELS:
        if normalized_text in group:
            return sorted(group - {normalized_text})
    return []


def _usable(node: AccessibilityNode) -> bool:
    return bool(
        node.enabled and node.visible and not node.offscreen
        and node.bbox is not None and node.bbox.is_valid()
    )


def match_nodes(nodes: Sequence[AccessibilityNode], text: str) -> List[AccessibilityNode]:
    """Nodos visibles que responden a ``text``, del mas preciso al menos preciso.

    Prueba el nombre exacto, sus equivalentes y, por ultimo, los nombres que lo
    contienen como palabras completas; se queda con el primer grupo que da algo.
    """
    query = _normalize_text(text)
    if not query:
        return []
    named = [(node, _normalize_text(node.name)) for node in nodes if _usable(node)]
    equivalents = equivalent_labels(query)
    for accepts in (
        lambda name: name == query,
        lambda name: name in equivalents,
        lambda name: _contains_term(name, (query,)) is not None,
    ):
        found = [node for node, name in named if name and accepts(name)]
        if found:
            return found
    return []


def _outermost(nodes: Sequence[AccessibilityNode], tree: Optional[AccessibilityTree]) -> List[AccessibilityNode]:
    """Quita los nodos que estan dentro de otro de la lista (el rotulo de un boton)."""
    if tree is None:
        return list(nodes)
    ids = {node.node_id for node in nodes}
    return [
        node for node in nodes
        if not any(ancestor.node_id in ids for ancestor in tree.ancestors_of(node.node_id))
    ]


class LiveElementResolver:
    """Encuentra elementos en la interfaz actual con ayuda del mapa de navegacion.

    Argumentos:
        navigator: ``UINavigator`` de la aplicacion abierta.
        allow_search_text: permiso explicito del usuario para escribir en el
            buscador de la aplicacion.
        max_states: estados del mapa que se visitan como mucho.
    """

    def __init__(self, navigator: UINavigator, allow_search_text: bool = False, max_states: int = 4) -> None:
        self.navigator = navigator
        self.allow_search_text = bool(allow_search_text)
        self.max_states = int(max_states)
        # Nodo encontrado por la ultima busqueda y la observacion de la que sale
        # (para quien vaya a pulsarlo); el resultado serializable no los lleva.
        self.last_node: Optional[AccessibilityNode] = None
        self.last_observed: Any = None

    # ---------------------------------------------------------------- busqueda

    def resolve(self, text: str, choice: Optional[int] = None) -> ElementResolution:
        """Busca ``text``. ``choice`` (desde 1) responde a una pregunta anterior."""
        if not _normalize_text(text):
            return ElementResolution(STATUS_NOT_FOUND, str(text or ""), reason="no se ha dicho que elemento buscar")
        self.last_node, self.last_observed = None, None
        steps: List[Dict[str, Any]] = []
        observed = self.navigator.observe()
        resolution = self._look(observed, text, choice, steps)
        if resolution is None:
            resolution, observed = self._look_in_map_states(observed, text, choice, steps)
        if resolution is None:
            resolution = self._look_with_search_field(observed, text, choice, steps)
        return resolution

    def _look(
        self, observed: Any, text: str, choice: Optional[int], steps: List[Dict[str, Any]]
    ) -> Optional[ElementResolution]:
        """Resultado en la interfaz observada, o ``None`` si no hay ningun candidato."""
        matches = match_nodes(observed.nodes(), text)
        # Un control accionable gana a un rotulo con el mismo texto.
        matches = [node for node in matches if node.actions] or matches
        matches = [
            node for node in matches
            if node in _outermost([m for m in matches if m.window_id == node.window_id], observed.tree_for(node))
        ]
        if not matches:
            return None
        matches.sort(key=lambda n: (n.bbox.top, n.bbox.left))
        if choice is not None and 1 <= choice <= len(matches):
            matches = [matches[choice - 1]]
        if len(matches) == 1:
            node = matches[0]
            self.last_node, self.last_observed = node, observed
            return ElementResolution(
                STATUS_FOUND, text, element_ref=element_reference(node, observed.tree_for(node)),
                bbox=list(node.bbox.to_tuple()), window_id=node.window_id, steps=steps,
            )
        candidates = [self._describe(node, observed) for node in matches]
        return ElementResolution(
            STATUS_AMBIGUOUS, text, steps=steps, candidates=candidates, question=self._question(text, candidates),
            reason="%d elementos coinciden" % len(candidates),
        )

    @staticmethod
    def _describe(node: AccessibilityNode, observed: Any) -> Dict[str, Any]:
        tree = observed.tree_for(node)
        ancestors = tree.ancestors_of(node.node_id) if tree is not None else []
        return {
            "name": node.name,
            "control_type": node.control_type,
            "container": next((a.name for a in ancestors if a.name), ""),
            "element_ref": element_reference(node, tree),
            "bbox": list(node.bbox.to_tuple()) if node.bbox is not None else None,
        }

    @staticmethod
    def _question(text: str, candidates: Sequence[Dict[str, Any]]) -> str:
        options = [
            "%d) %s%s" % (i, c["name"], " (en %s)" % c["container"] if c["container"] else "")
            for i, c in enumerate(candidates, 1)
        ]
        return "Hay %d elementos que coinciden con \u00ab%s\u00bb: %s. \u00bfCu\u00e1l quieres?" % (
            len(options), text, "; ".join(options))

    # -------------------------------------------------------------- navegacion

    def _states_to_visit(self, text: str) -> List[str]:
        """Estados del mapa donde mirar, del mas cercano a la raiz al mas lejano.

        Son los que tenian el elemento al calibrar o, si es contenido nuevo, los
        que tienen listas. De cada elemento o lista solo interesa el estado mas
        cercano: una lista siempre visible esta en todos.
        """
        states = self.navigator.data.get("states") or {}
        labels = [text, *equivalent_labels(_normalize_text(text))]
        places = [
            (str(found["element"].get("key")), found["state_id"])
            for label in labels for found in find_elements(self.navigator.data, label)
        ] or [
            (str(element.get("parent_name") or element.get("key")), state_id)
            for state_id, state in states.items() for element in state.get("elements") or []
            if element.get("native_role") in NAVIGATION_ROLES
        ]
        nearest: Dict[str, Tuple[int, str]] = {}
        for key, state_id in places:
            entry = (int(states[state_id].get("depth") or 0), state_id)
            nearest[key] = min(nearest.get(key, entry), entry)
        ordered = [state_id for _, state_id in sorted(nearest.values())]
        return list(dict.fromkeys(ordered))[:self.max_states]

    def _look_in_map_states(
        self, observed: Any, text: str, choice: Optional[int], steps: List[Dict[str, Any]]
    ) -> Tuple[Optional[ElementResolution], Any]:
        """Visita los estados candidatos; devuelve el resultado y la ultima observacion."""
        navigator = self.navigator
        for state_id in self._states_to_visit(text):
            if navigator.matches_state(observed, state_id)[0]:
                continue  # ya se ha mirado aqui
            at_root = navigator.matches_state(observed, navigator.data["root_state_id"])[0]
            # Un tramo que fallo una vez (un aviso delante, una carga lenta) se vuelve a probar.
            outcome = navigator.go_to(state_id, from_root=not at_root, revalidate=True)
            steps.extend(step.to_dict() for step in outcome.steps)
            observed = navigator.observe()
            if not outcome.ok:
                logger.info("[RESOLVEDOR] no se llego a un estado del mapa: %s", outcome.reason)
                continue
            resolution = self._look(observed, text, choice, steps)
            if resolution is not None:
                return resolution, observed
        return None, observed

    # ---------------------------------------------------------------- buscador

    @staticmethod
    def _search_field(observed: Any) -> Optional[AccessibilityNode]:
        fields = [
            node for node in observed.nodes()
            if node.native_role in SEARCH_FIELD_ROLES and _usable(node) and (
                node.native_role == "AXSearchField"
                or _contains_term(_normalize_text("%s %s" % (node.name, node.identifier)), SEARCH_FIELD_LABELS)
            )
        ]
        return fields[0] if len(fields) == 1 else None

    def _look_with_search_field(
        self, observed: Any, text: str, choice: Optional[int], steps: List[Dict[str, Any]]
    ) -> ElementResolution:
        missing = ElementResolution(
            STATUS_NOT_FOUND, text, steps=steps, reason="el elemento no esta en la interfaz ni en los estados del mapa")
        search_field = self._search_field(observed)
        if search_field is None:
            return missing
        if not self.allow_search_text:
            missing.needs_text_permission = True
            missing.question = (
                "No veo \u00ab%s\u00bb. \u00bfQuieres que lo escriba en el buscador de la aplicaci\u00f3n?" % text)
            return missing
        typed = self.navigator.type_in_node(search_field, text, allow_text=True)
        steps.append(typed.to_dict())
        if not typed.pointer_ok:
            missing.reason = typed.reason
            return missing
        return self._look(self.navigator.observe(), text, choice, steps) or missing


__all__ = [
    "STATUS_FOUND",
    "STATUS_AMBIGUOUS",
    "STATUS_NOT_FOUND",
    "EQUIVALENT_LABELS",
    "ElementResolution",
    "LiveElementResolver",
    "equivalent_labels",
    "match_nodes",
]
