# src/memory/entity_resolver.py
"""
Sistema de resolucion avanzada de entidades para FASE 5 - DOMAIN MEMORY.

Implementa:
- Resolucion de entidades con contexto
- Manejo de ambiguedades
- Busqueda semantica
- Integracion con HTN y Goals
"""

import dataclasses
import re
import difflib
from typing import List, Dict, Any, Optional
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlparse, parse_qs

from src.core.log import get_logger
from src.memory.storage import (
    DEFAULT_USER_ID,
    Entity,
    EntityAttribute,
    MemoryManager,
    UserPreference,
    get_memory_manager,
)

logger = get_logger(__name__)

# Metodos de resolucion que no dan una entidad conocida del catalogo.
UNRESOLVED_METHODS = frozenset({"temporary_creation", "url_parsing"})
# Un nombre o alias mas corto no cuenta como mencion dentro de una frase.
MIN_MENTION_CHARS = 3
# Una preferencia aprendida solo desempata con esta confianza y estos usos.
PREFERENCE_MIN_CONFIDENCE = 0.7
PREFERENCE_MIN_USES = 3
# Si las dos mejores candidatas difieren menos que esto, no se elige ninguna.
AMBIGUITY_GAP = 0.05


@dataclass
class EntityResolutionResult:
    """Resultado de la resolucion de entidad.

    Con ``is_ambiguous`` hay varias candidatas igual de probables: ``entity`` es
    solo la primera, ``alternatives`` el resto, y quien consume debe preguntar
    en vez de actuar. ``is_resolved`` dice si hay una entidad conocida y unica.
    """
    entity: Entity
    confidence: float
    resolution_method: str
    alternatives: List[Entity]
    context_used: Dict[str, Any]
    timestamp: str
    is_ambiguous: bool = False
    ambiguity_reason: Optional[str] = None

    @property
    def is_resolved(self) -> bool:
        return not self.is_ambiguous and self.resolution_method not in UNRESOLVED_METHODS


@dataclass
class ResolutionContext:
    """Contexto para resolucion de entidades."""
    conversation_history: List[Dict[str, Any]]
    current_intent: Optional[str]
    recent_entities: List[str]
    user_preferences: Dict[str, Any]
    session_info: Dict[str, Any]


class EntityResolver:
    """Sistema avanzado de resolucion de entidades."""
    
    def __init__(self, memory_manager: Optional[MemoryManager] = None, app_manager: Optional[Any] = None):
        # Por defecto, la memoria compartida: otra instancia tendria su propia
        # cache y leeria datos atrasados.
        self.memory_manager = memory_manager or get_memory_manager()
        self.resolution_threshold = 0.7
        self.max_alternatives = 3
        self.default_user_id = DEFAULT_USER_ID
        # Gestor del catalogo global de aplicaciones (ApplicationManager /
        # entities.json): se consulta primero para identidad, nombres y aliases
        # de aplicaciones (unidad 3.8.5.1.4.11.7). Se resuelve perezosamente
        # en el primer uso para evitar importacion circular al cargar el modulo
        # (`src.hands.apps.applications_core` depende de `src.memory`).
        self.app_manager = app_manager
        self._app_manager_resuelto = app_manager is not None
        
        # Patrones para diferentes tipos de entidades
        self.patterns = {
            'streamer': re.compile(r'@?[\w_]+', re.IGNORECASE),
            'application': re.compile(r'[\w\s]+(?:app|program|software)', re.IGNORECASE),
            'platform': re.compile(r'(twitch|youtube|tiktok|twitter|instagram)', re.IGNORECASE),
            'website': re.compile(r'https?://[\w\.\-]+', re.IGNORECASE)
        }
        
        # Expresiones regulares para deteccion y parseo de URLs
        self.url_patterns = {
            'full_url': re.compile(r'https?://[^\s<>"]+\.[^\s<>"]+[^\s<>"]*'),
            'domain': re.compile(r'^(?:https?:\/\/)?(?:www\.)?([^\/?:]+)'),
            'twitch_channel': re.compile(r'https?:\/\/(?:www\.)?twitch\.tv\/([^\/\?\s]+)'),
            'youtube_channel': re.compile(r'https?:\/\/(?:www\.)?youtube\.com(?:\/(?:c\/|channel\/|user\/))?([^\/\?\s]+)'),
            'generic_path': re.compile(r'\/([^\/\?\s]+)')
        }
    
    def resolve_entity(self, 
                      entity_reference: str, 
                      context: Optional[ResolutionContext] = None,
                      entity_type: Optional[str] = None) -> EntityResolutionResult:
        """
        Resuelve una referencia de entidad a una entidad especifica.
        
        Args:
            entity_reference: Referencia a la entidad (nombre, alias, URL, etc.)
            context: Contexto de resolucion
            entity_type: Tipo especifico de entidad (opcional)
            
        Returns:
            EntityResolutionResult con la entidad resuelta y alternativas
        """
        
        normalized_ref = self._normalize_reference(entity_reference)
        ctx = context or ResolutionContext([], None, [], {}, {})
        if not normalized_ref:
            # Sin texto no hay nada que buscar (una cadena vacia casaba con todo).
            return self._create_temporary_entity(normalized_ref, entity_type)

        # 0. Catalogo global primero: identidad, nombres y aliases de la
        #    aplicacion (ApplicationManager / entities.json, 3.8.5.1.4.11.7).
        from_catalog = self._resolve_in_catalog(normalized_ref, entity_type, ctx)
        if from_catalog is not None:
            return from_catalog

        # 1-4. Memoria de dominio: nombre/alias/etiqueta exactos, mencion dentro
        #      de la frase, parecido y propiedades. Gana el primer paso que da algo.
        for method, finder in (
            ("exact_match", self._find_exact_matches),
            ("mention_match", self._find_mention_matches),
            ("fuzzy_match", self._find_fuzzy_matches),
            ("property_match", self._find_by_properties),
        ):
            matches = finder(normalized_ref, entity_type)
            if matches:
                return self._select_best_match(matches, normalized_ref, ctx, method)

        return self._create_temporary_entity(normalized_ref, entity_type)

    def _resolve_in_catalog(
        self, reference: str, entity_type: Optional[str], context: "ResolutionContext"
    ) -> Optional[EntityResolutionResult]:
        """Aplicacion del catalogo global con ese nombre o alias, o ``None``."""
        if entity_type is not None and str(entity_type or "").strip().lower() != "application":
            return None
        if self.app_manager is None and not self._app_manager_resuelto:
            from src.hands.apps.applications_core import get_application_manager

            self.app_manager = get_application_manager()
            self._app_manager_resuelto = True
        app = self.app_manager.get_application(reference)
        if app is None:
            return None
        return EntityResolutionResult(
            entity=self._entidad_desde_conocimiento_aplicacion(app),
            confidence=1.0,
            resolution_method="catalogo_global_aplicacion",
            alternatives=[],
            context_used=dataclasses.asdict(context),
            timestamp=datetime.now().isoformat(),
        )

    def resolve_entities_batch(self, 
                              entity_references: List[str],
                              context: Optional[ResolutionContext] = None) -> List[EntityResolutionResult]:
        """
        Resuelve multiples entidades en lote.
        """
        results = []
        # Contexto propio: las entidades del lote no se mezclan con el del llamador.
        context = dataclasses.replace(
            context or ResolutionContext([], None, [], {}, {}), recent_entities=[])
        
        for ref in entity_references:
            result = self.resolve_entity(ref, context)
            results.append(result)
            if result.is_resolved:
                context.recent_entities.append(result.entity.id)
        
        return results
    
    def _normalize_reference(self, reference: str) -> str:
        """Normaliza una referencia de entidad."""
        if not reference:
            return ""
        
        # Eliminar espacios extra
        normalized = re.sub(r'\s+', ' ', reference.strip())
        
        # Convertir a minusculas para comparacion
        normalized = normalized.lower()
        
        # Eliminar caracteres especiales comunes (manteniendo @ para usernames)
        normalized = re.sub(r'[^\w\s\-@]', '', normalized)
        
        return normalized
    
    def _find_exact_matches(self, reference: str, entity_type: Optional[str]) -> List[Entity]:
        """Entidades cuyo nombre es la referencia; si no hay, por alias; si no, por etiqueta.

        ``find_entities`` busca por subcadena (tambien en las propiedades): aqui
        solo vale la igualdad, para que "twitch" sea la aplicacion Twitch y no
        cualquier entidad con twitch.tv en su URL.
        """
        candidates = self.memory_manager.find_entities(reference, entity_type)
        # Un registro con nombre, aliases o etiquetas nulos no casa ni rompe.
        for values_of in (lambda e: [e.name or ""], lambda e: e.aliases or [], lambda e: e.tags or []):
            found = [
                entity for entity in candidates
                if reference in {self._normalize_reference(str(value)) for value in values_of(entity)}
            ]
            if found:
                return found
        return []

    def _find_mention_matches(self, reference: str, entity_type: Optional[str]) -> List[Entity]:
        """Entidades cuyo nombre o alias aparece en la frase como palabras completas.

        "cierra chrome" nombra a Chrome aunque la frase entera no se parezca a su
        nombre. Una mencion contenida en otra mas larga no cuenta ("visual studio"
        dentro de "visual studio code"). Si la frase nombra cosas distintas no se
        decide aqui; si varias entidades comparten la misma mencion se devuelven
        todas, para que se pregunte.
        """
        padded = " %s " % reference
        entities = (
            self.memory_manager.get_entities_by_type(entity_type) if entity_type
            else self.memory_manager.find_entities()
        )
        mentioned: List[Any] = []
        for entity in entities:
            forms = {
                self._normalize_reference(str(value)) for value in [entity.name or "", *(entity.aliases or [])]
            }
            said = [form for form in forms if len(form) >= MIN_MENTION_CHARS and " %s " % form in padded]
            if said:
                mentioned.append((entity, max(said, key=len)))
        texts = {said for _, said in mentioned}
        outer = {text for text in texts if not any(text != other and " %s " % text in " %s " % other for other in texts)}
        if len(outer) != 1:
            return []
        found = [entity for entity, said in mentioned if said in outer]
        for entity in found:
            entity.confidence = 0.9
        return found

    def _find_fuzzy_matches(self, reference: str, entity_type: Optional[str]) -> List[Entity]:
        """Busca coincidencias difusas."""
        matches = []
        all_entities = self.memory_manager.find_entities() if not entity_type else self.memory_manager.get_entities_by_type(entity_type)
        
        for entity in all_entities:
            # Mejor parecido con el nombre, un alias o una etiqueta (los nulos no cuentan).
            texts = [entity.name or "", *(entity.aliases or []), *(entity.tags or [])]
            best_similarity = max(
                difflib.SequenceMatcher(None, reference, str(text).lower()).ratio() for text in texts
            )
            
            if best_similarity >= self.resolution_threshold:
                entity.confidence = best_similarity
                matches.append(entity)
        
        # Ordenar por similitud
        matches.sort(key=lambda x: x.confidence, reverse=True)
        return matches[:self.max_alternatives]
    
    def _find_by_properties(self, reference: str, entity_type: Optional[str]) -> List[Entity]:
        """Busca entidades por propiedades."""
        matches = []
        
        # Buscar por URL
        url_matches = self.memory_manager.find_entities_by_property('url', reference)
        matches.extend(url_matches)
        
        # Buscar por otras propiedades comunes
        common_properties = ['username', 'channel', 'domain']
        for prop in common_properties:
            prop_matches = self.memory_manager.find_entities_by_property(prop, reference)
            matches.extend(prop_matches)
        
        # Eliminar duplicados y lo que no es del tipo pedido
        unique_matches = []
        seen_ids = set()
        for entity in matches:
            if entity.id not in seen_ids and (not entity_type or entity.type == entity_type):
                unique_matches.append(entity)
                seen_ids.add(entity.id)
        
        return unique_matches
    
    def _select_best_match(self, 
                          matches: List[Entity], 
                          reference: str, 
                          context: ResolutionContext,
                          method: str = "exact_match") -> EntityResolutionResult:
        """Una coincidencia se usa; con varias decide el contexto y, si no basta, es ambigua."""
        matches = self._one_per_application(matches)
        if not matches:
            return self._create_temporary_entity(reference, None)
        # Copia: el contexto del llamador puede cambiar despues (resolucion en lote).
        context_used = dataclasses.asdict(context)
        now = datetime.now().isoformat()

        if len(matches) == 1:
            confidence = 1.0 if method == "exact_match" else float(matches[0].confidence)
            return EntityResolutionResult(matches[0], confidence, method, [], context_used, now)

        chosen = self._disambiguate_with_context(matches, context) or self._clear_winner(matches)
        if chosen is None:
            return EntityResolutionResult(
                entity=matches[0],
                confidence=float(matches[0].confidence),
                resolution_method="ambiguous",
                alternatives=matches[1:self.max_alternatives],
                context_used=context_used,
                timestamp=now,
                is_ambiguous=True,
                ambiguity_reason="%d entidades coinciden con '%s' y nada las distingue" % (len(matches), reference),
            )
        alternatives = [m for m in matches if m.id != chosen.id][:self.max_alternatives-1]
        return EntityResolutionResult(
            chosen, float(chosen.confidence), "context_disambiguation", alternatives, context_used, now)

    @staticmethod
    def _one_per_application(matches: List[Entity]) -> List[Entity]:
        """Dos registros de la misma aplicacion cuentan como uno (queda el primero).

        El catalogo puede tener "Chrome" (aplicacion base) y "Google Chrome"
        (descubierta): para el gestor de aplicaciones son la misma clave, y
        tratarlas como dos candidatas convertia "abre chrome" en una ambiguedad.
        """
        from src.hands.apps.applications_core import ApplicationManager

        seen = set()
        unique: List[Entity] = []
        for entity in matches:
            key = ApplicationManager._normalize_name(entity.name or "") if entity.type == "application" else entity.id
            if (entity.type, key) not in seen:
                seen.add((entity.type, key))
                unique.append(entity)
        return unique

    @staticmethod
    def _clear_winner(matches: List[Entity]) -> Optional[Entity]:
        """La candidata que supera con claridad a la segunda, o ``None`` si hay empate."""
        ordered = sorted(matches, key=lambda entity: entity.confidence, reverse=True)
        if float(ordered[0].confidence) - float(ordered[1].confidence) >= AMBIGUITY_GAP:
            return ordered[0]
        return None

    def _disambiguate_with_context(self, matches: List[Entity], context: ResolutionContext) -> Optional[Entity]:
        """Candidata que senala la evidencia disponible, o ``None`` si no hay ninguna.

        Evidencia, en orden: preferencia aprendida de resultados confirmados
        (``learn_from_resolution``), preferencias del contexto, entidades recientes
        y menciones en el historial. Resolver no escribe nada: solo se aprende
        cuando hay un resultado.
        """
        by_id = {entity.id: entity for entity in matches}
        learned = self.memory_manager.get_user_preferences(self.default_user_id, "entity_resolution")
        preferred = [
            pref.preference_value for pref in learned
            if pref.confidence > PREFERENCE_MIN_CONFIDENCE and pref.usage_count >= PREFERENCE_MIN_USES
        ]
        preferred += list((context.user_preferences or {}).get("preferred_entities", []))
        preferred += list(context.recent_entities or [])
        for entity_id in preferred:
            if entity_id in by_id:
                return by_id[entity_id]

        mentions: Dict[str, int] = {}
        for entry in (context.conversation_history or [])[-5:]:
            for entity_id in entry.get("entities", []) or []:
                if entity_id in by_id:
                    mentions[entity_id] = mentions.get(entity_id, 0) + 1
        if mentions:
            return by_id[max(mentions.items(), key=lambda item: item[1])[0]]
        return None
    
    def _create_temporary_entity(self, reference: str, entity_type: Optional[str]) -> EntityResolutionResult:
        """Crea una entidad temporal para referencias no encontradas."""
        temp_entity = Entity(
            id=f"temp_{datetime.now().timestamp()}",
            type=entity_type or "unknown",
            name=reference,
            properties={"reference": reference},
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
            aliases=[reference],
            confidence=0.5,
            tags=["temporary", "unresolved"]
        )
        
        
        return EntityResolutionResult(
            entity=temp_entity,
            confidence=0.5,
            resolution_method="temporary_creation",
            alternatives=[],
            context_used={},
            timestamp=datetime.now().isoformat()
        )
    
    def _entidad_desde_conocimiento_aplicacion(self, app: Any) -> Entity:
        """
        Construye una `Entity` a partir del `ApplicationKnowledge` del catalogo
        global (`ApplicationManager` / `entities.json`).

        Reutiliza la identidad estable del gestor (`app_<clave normalizada>`)
        y conserva nombre, aliases, ejecutable, URL, capacidades, estados y
        tipo de la entidad global. Nunca incorpora rutas absolutas como base
        de la identidad (unidad 3.8.5.1.4.11.7).
        """
        from src.hands.apps.applications_core import ApplicationManager

        clave = ApplicationManager._normalize_name(app.name)
        aliases: list[str] = []
        if app.metadata and isinstance(app.metadata, dict):
            aliases = [str(a) for a in (app.metadata.get("aliases") or [])]
        ahora = datetime.now().isoformat()
        propiedades: dict[str, Any] = {
            "type": app.type,
            "executable": app.executable,
            "url": app.url,
            "login_required": app.login_required,
            "capabilities": [
                cap.capability.value for cap in (app.capabilities or [])
            ],
            "ui_elements": [
                {
                    "name": elemento.name,
                    "type": elemento.type,
                    "description": elemento.description,
                    "required_capability": (
                        elemento.required_capability.value
                        if elemento.required_capability is not None
                        else None
                    ),
                }
                for elemento in (app.ui_elements or [])
            ],
            "states": [estado.value for estado in (app.states or [])],
        }
        metadata = app.metadata if isinstance(app.metadata, dict) else {}
        return Entity(
            # La misma identidad que el catalogo (una entidad legacy conserva su id).
            id=str(metadata.get("entity_id") or f"app_{clave}"),
            type="application",
            name=app.name,
            properties=propiedades,
            aliases=aliases,
            tags=[app.type] if app.type else [],
            confidence=1.0,
            created_at=ahora,
            updated_at=ahora,
        )

    def get_entity_suggestions(self, 
                              partial_text: str, 
                              entity_type: Optional[str] = None,
                              limit: int = 5) -> List[Entity]:
        """
        Obtiene sugerencias de entidades basadas en texto parcial.
        """
        suggestions = []
        
        # Buscar entidades que coincidan con el texto parcial
        all_entities = self.memory_manager.find_entities() if not entity_type else self.memory_manager.get_entities_by_type(entity_type)
        
        for entity in all_entities:
            # Verificar si el texto parcial esta en el nombre, aliases o tags
            partial_lower = partial_text.lower()
            
            if (partial_lower in entity.name.lower() or
                any(partial_lower in alias.lower() for alias in entity.aliases) or
                any(partial_lower in tag.lower() for tag in entity.tags)):
                
                suggestions.append(entity)
                
                if len(suggestions) >= limit:
                    break
        
        return suggestions
    
    def resolve_url(self, 
                   url_input: str, 
                   context: Optional[ResolutionContext] = None) -> EntityResolutionResult:
        """
        Resuelve una URL a una entidad especifica del sistema.
        
        Args:
            url_input: URL completa o parcial del usuario
            context: Contexto de resolucion
            
        Returns:
            EntityResolutionResult con la entidad asociada a la URL
        """
        logger.info(f"Resolviendo URL: {url_input}")
        
        # Normalizar la URL
        normalized_url = self._normalize_url(url_input)
        
        # 1. Intentar parsear y extraer informacion de la URL
        url_info = self._parse_url(normalized_url)
        
        # 2. Buscar entidades por URL exacta
        if url_info.get('full_url'):
            url_matches = self.memory_manager.find_entities_by_property('url', url_info['full_url'])
            if url_matches:
                return self._select_best_match(url_matches, normalized_url, context or ResolutionContext([], None, [], {}, {}))
        
        # 3. Buscar por dominio
        if url_info.get('domain'):
            domain_matches = self.memory_manager.find_entities_by_property('domain', url_info['domain'])
            if domain_matches:
                return self._select_best_match(domain_matches, normalized_url, context or ResolutionContext([], None, [], {}, {}))
        
        # 4. Canal o usuario de la URL: solo si es el nombre o un alias de una
        #    entidad. Ser del mismo tipo que la plataforma no identifica a nadie
        #    (cualquier URL de Twitch resolvia al unico streamer del catalogo).
        if url_info.get('channel_name'):
            channel_matches = self._find_exact_matches(self._normalize_reference(url_info['channel_name']), None)
            if channel_matches:
                return self._select_best_match(channel_matches, normalized_url, context or ResolutionContext([], None, [], {}, {}))
        
        # 5. Si no hay coincidencias, crear entidad temporal con informacion de URL
        return self._create_entity_from_url(url_info, normalized_url, context or ResolutionContext([], None, [], {}, {}))
    
    def extract_urls_from_text(self, text: str) -> List[str]:
        """
        Extrae todas las URLs de un texto.
        
        Args:
            text: Texto que puede contener URLs
            
        Returns:
            Lista de URLs encontradas
        """
        urls = []
        
        # Buscar URLs completas con expresion mas conservadora
        full_url_pattern = re.compile(r'https?://[^\s<>"]+\.[^\s<>"]+[^\s<>"]*')
        full_url_matches = full_url_pattern.findall(text)
        
        for match in full_url_matches:
            # Limpiar la URL de caracteres no deseados
            clean_url = match.rstrip('.,;:!?')
            if clean_url and clean_url not in urls:
                urls.append(clean_url)
        
        # Buscar dominios sin protocolo (siempre, no solo si no hay URLs)
        domain_pattern = re.compile(r'\b[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b')
        domain_matches = domain_pattern.findall(text)
        
        for domain in domain_matches:
            # Verificar que no es parte de una URL ya encontrada
            if not any(domain in url for url in urls):
                clean_domain = domain.rstrip('.,;:!?')
                if clean_domain and '.' in clean_domain:
                    full_domain_url = f"https://{clean_domain}"
                    if full_domain_url not in urls:
                        urls.append(full_domain_url)
        
        return urls
    
    def _normalize_url(self, url_input: str) -> str:
        """
        Normaliza una URL de entrada.
        
        Args:
            url_input: URL cruda del usuario
            
        Returns:
            URL normalizada
        """
        if not url_input:
            return ""
        
        # Si no tiene protocolo, anadir https://
        if not url_input.startswith(('http://', 'https://')):
            url_input = f"https://{url_input}"
        
        # Eliminar caracteres finales no deseados
        url_input = url_input.rstrip('.,;:!?')
        
        return url_input
    
    def _parse_url(self, url: str) -> Dict[str, Any]:
        """
        Parsea una URL y extrae informacion estructurada.
        
        Args:
            url: URL normalizada
            
        Returns:
            Diccionario con informacion extraida
        """
        url_info = {
            'full_url': url,
            'domain': '',
            'platform': '',
            'channel_name': '',
            'path': '',
            'params': {}
        }
        
        try:
            parsed = urlparse(url)
            
            # Extraer dominio principal
            domain = parsed.netloc.replace('www.', '')
            url_info['domain'] = domain
            
            # Determinar plataforma basada en dominio
            if 'twitch.tv' in domain:
                url_info['platform'] = 'streamer'
                # Extraer nombre de canal
                channel_match = self.url_patterns['twitch_channel'].search(url)
                if channel_match:
                    url_info['channel_name'] = channel_match.group(1)
            elif 'youtube.com' in domain or 'youtu.be' in domain:
                url_info['platform'] = 'application'
                # Extraer ID de canal/usuario
                channel_match = self.url_patterns['youtube_channel'].search(url)
                if channel_match:
                    url_info['channel_name'] = channel_match.group(1)
            elif 'github.com' in domain:
                url_info['platform'] = 'application'
            elif 'spotify.com' in domain:
                url_info['platform'] = 'application'
            
            # Extraer path principal
            if parsed.path:
                path_parts = [part for part in parsed.path.split('/') if part]
                if path_parts:
                    url_info['path'] = path_parts[0]
            
            # Extraer parametros
            if parsed.query:
                url_info['params'] = parse_qs(parsed.query)
                
        except Exception as e:
            logger.debug("EntityResolver._parse_url: %s", e)
        
        return url_info
    
    def _create_entity_from_url(self, url_info: Dict[str, Any], url: str, context: ResolutionContext) -> EntityResolutionResult:
        """
        Crea una entidad basada en informacion de URL.
        
        Args:
            url_info: Informacion parseada de la URL
            url: URL original
            context: Contexto de resolucion
            
        Returns:
            EntityResolutionResult con la entidad creada
        """
        # Determinar tipo de entidad basado en plataforma
        platform = url_info.get('platform', '')
        if platform:
            entity_type = platform
        else:
            entity_type = 'unknown'
        
        # Crear propiedades basicas
        properties = {
            'url': url_info['full_url'],
            'domain': url_info['domain'],
            'source_url': url
        }
        
        # Anadir informacion especifica de plataforma
        if entity_type == 'streamer':
            properties['platform'] = 'twitch'
            if url_info.get('channel_name'):
                properties['channel'] = url_info['channel_name']
                # Usar nombre de canal como nombre principal
                entity_name = url_info['channel_name']
            else:
                entity_name = url_info['domain'].replace('.twitch.tv', '')
        elif entity_type == 'application':
            properties['platform'] = 'web'
            entity_name = url_info['domain'].replace('.com', '').replace('.www', '')
        else:
            entity_name = url_info['domain']
        
        # Crear entidad temporal
        temp_entity = Entity(
            id=f"url_{datetime.now().timestamp()}",
            type=entity_type,
            name=entity_name,
            properties=properties,
            created_at=datetime.now().isoformat(),
            updated_at=datetime.now().isoformat(),
            aliases=[entity_name, url_info['domain']],
            confidence=0.6,
            tags=["url_resolved", "temporary"]
        )
        
        logger.info("_create_entity_from_url")
        
        return EntityResolutionResult(
            entity=temp_entity,
            confidence=0.6,
            resolution_method="url_parsing",
            alternatives=[],
            context_used=dataclasses.asdict(context),
            timestamp=datetime.now().isoformat()
        )
    
    def get_url_suggestions(self, 
                          partial_url: str, 
                          limit: int = 5) -> List[Entity]:
        """
        Obtiene sugerencias de entidades basadas en URL parcial.
        
        Args:
            partial_url: URL parcial para buscar coincidencias
            limit: Numero maximo de sugerencias
            
        Returns:
            Lista de entidades sugeridas
        """
        suggestions = []
        
        # Buscar por dominio parcial
        all_entities = self.memory_manager.find_entities()
        
        for entity in all_entities:
            # Verificar si el dominio parcial esta en las propiedades de la entidad
            if 'domain' in entity.properties:
                domain = entity.properties['domain']
                if partial_url.lower() in domain.lower():
                    suggestions.append(entity)
            
            # Verificar si la URL parcial esta en las propiedades
            if 'url' in entity.properties:
                url = entity.properties['url']
                if partial_url.lower() in url.lower():
                    suggestions.append(entity)
            
            if len(suggestions) >= limit:
                break
        
        return suggestions
    
    def learn_from_resolution(self, 
                            result: EntityResolutionResult, 
                            user_feedback: Optional[bool] = None) -> None:
        """
        Aprende de los resultados de resolucion para mejorar futuras resoluciones.
        """
        # Solo se aprende de un resultado observado sobre una entidad conocida.
        # La preferencia va a ``user_preferences.json``: la entidad del catalogo no
        # se toca (antes se reescribia con propiedades reconstruidas).
        if user_feedback is None or not result.is_resolved:
            return
        self.memory_manager.learn_user_preference(
            self.default_user_id, result.entity.id, "resolution", bool(user_feedback))
        logger.info("Preferencia de resolucion de %s: %s", result.entity.id, "acierto" if user_feedback else "fallo")
    
    # Metodos para gestion de preferencias (SUBFASE 5.4)
    
    def set_user_preference(self, entity_id: str, preference_type: str, 
                          preference_value: Any, context: Optional[Dict[str, Any]] = None) -> bool:
        """Establece una preferencia de usuario para una entidad."""
        try:
            return self.memory_manager.update_user_preference(
                self.default_user_id, 
                preference_type, 
                entity_id, 
                preference_value, 
                context
            )
        except Exception as e:
            logger.debug("EntityResolver.set_user_preference: %s", e)
            return False
    
    def get_user_preferences_for_entity(self, entity_id: str) -> List[UserPreference]:
        """Obtiene todas las preferencias del usuario para una entidad especifica."""
        try:
            return self.memory_manager.get_user_preferences(self.default_user_id, f"entity_{entity_id}")
        except Exception as e:
            logger.debug("EntityResolver.get_user_preferences_for_entity: %s", e)
            return []
    
    def get_preferred_entities(self, preference_type: str = None) -> List[Entity]:
        """Obtiene entidades preferidas por el usuario."""
        try:
            preferences = self.memory_manager.get_user_preferences(self.default_user_id, preference_type)
            
            preferred_entities = []
            for pref in preferences:
                if pref.confidence > 0.7:  # Umbral de preferencia
                    entity = self.memory_manager.get_entity(pref.preference_value)
                    if entity:
                        preferred_entities.append(entity)
            
            return preferred_entities
        except Exception as e:
            logger.debug("EntityResolver.get_preferred_entities: %s", e)
            return []
    
    # Metodos para gestion de atributos extendidos (SUBFASE 5.4)
    
    def set_entity_attribute(self, entity_id: str, attribute_name: str, 
                           attribute_value: Any, attribute_type: str = "string",
                           source: str = "resolver", metadata: Optional[Dict[str, Any]] = None) -> bool:
        """Establece un atributo extendido para una entidad."""
        try:
            return self.memory_manager.update_entity_attribute(
                entity_id, 
                attribute_name, 
                attribute_value, 
                attribute_type, 
                source, 
                metadata
            )
        except Exception as e:
            logger.debug("EntityResolver.set_entity_attribute: %s", e)
            return False
    
    def get_entity_attributes(self, entity_id: str) -> List[EntityAttribute]:
        """Obtiene todos los atributos extendidos de una entidad."""
        try:
            return self.memory_manager.get_entity_attributes(entity_id)
        except Exception as e:
            logger.debug("EntityResolver.get_entity_attributes: %s", e)
            return []
    
    def get_entities_with_attribute(self, attribute_name: str, attribute_value: Any) -> List[Entity]:
        """Busca entidades que tienen un atributo especifico."""
        try:
            return self.memory_manager.get_entities_by_attribute(attribute_name, attribute_value)
        except Exception as e:
            logger.debug("EntityResolver.get_entities_with_attribute: %s", e)
            return []
    
    def learn_entity_interaction(self, entity_id: str, interaction_type: str, 
                               success: bool = True, metadata: Optional[Dict[str, Any]] = None) -> bool:
        """Aprende de interacciones con entidades y actualiza atributos."""
        try:
            # Aprender preferencia de usuario
            self.memory_manager.learn_user_preference(self.default_user_id, entity_id, interaction_type, success)
            
            # Actualizar atributo de interaccion
            interaction_count_key = f"interaction_count_{interaction_type}"
            current_count = 0
            
            # Obtener contador actual
            current_attr = self.memory_manager.get_entity_attribute(entity_id, interaction_count_key)
            if current_attr:
                current_count = int(current_attr.attribute_value)
            
            # Actualizar contador
            new_count = current_count + 1
            self.set_entity_attribute(
                entity_id, 
                interaction_count_key, 
                new_count, 
                "integer", 
                "interaction_learning",
                {"interaction_type": interaction_type, "success": success, **(metadata or {})}
            )
            
            logger.info(f"Interaccion aprendida para entidad {entity_id}: {interaction_type} ({'success' if success else 'failure'}")
            return True
            
        except Exception as e:
            logger.debug("EntityResolver.learn_entity_interaction: %s", e)
            return False


_entity_resolver: Optional[EntityResolver] = None


def get_entity_resolver() -> EntityResolver:
    """Resolutor compartido sobre la memoria global actual, creado al primer uso."""
    global _entity_resolver
    manager = get_memory_manager()
    if _entity_resolver is None or _entity_resolver.memory_manager is not manager:
        _entity_resolver = EntityResolver(manager)
    return _entity_resolver


def __getattr__(name: str) -> Any:
    # Compatibilidad: ``entity_resolver`` era una instancia creada al importar el
    # modulo (leia data/memory antes de que nadie pudiera elegir otra memoria).
    if name == "entity_resolver":
        return get_entity_resolver()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
