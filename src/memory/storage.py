# src/memory/storage.py
"""
Sistema de almacenamiento mejorado para soportar planificacion jerarquica.

Implementa:
- FASE 3: Estado del mundo con tipos especificos
- FASE 5: Memoria de dominio avanzada con entidades y relaciones
- FASE 6-7: Soporte para planes y ejecuciones
- FASE 18: Estadisticas de aprendizaje para optimizacion
- Manejo avanzado de cache para rendimiento
"""

import copy
import json
import os
import re
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, List, Dict, Optional, Union
from enum import Enum
from dataclasses import dataclass, asdict, field
from abc import ABC, abstractmethod
import threading

from urllib.parse import urlsplit

from src.core.atomic_write import replace_file
from src.core.log import get_logger
from src.core.config import get_project_root

logger = get_logger(__name__)

SEED_CATALOG_NAME = "catalogo_inicial.json"

# Usuario unico de JARVIS: con el se guardan y se leen las preferencias.
DEFAULT_USER_ID = "default_user"
MAX_CONVERSATIONAL_RECORDS = 1000
# "escribe mi clave es 1234", "teclea...", "dicta...": desde el verbo hasta el final.
_DICTATION = re.compile(r"\b(escr[i\u00ed]b\w+|tecle\w+|d[i\u00ed]ct\w+)\s.+", re.IGNORECASE | re.DOTALL)


def without_dictation(sentence: str) -> str:
    """La frase sin lo que se dicta, que puede ser privado: no se guarda ni va al registro."""
    return _DICTATION.sub(r"\1 ...", str(sentence or ""))


def _es_entidad_recuperable(valor: Any) -> bool:
    return (
        isinstance(valor, dict)
        and isinstance(valor.get("id"), str) and bool(valor.get("id").strip())
        and isinstance(valor.get("type"), str)
        and "name" in valor
        # "properties" distingue una entidad de los objetos que lleva dentro
        # (elementos UI, capacidades), que no la tienen.
        and "properties" in valor
    )


def _recuperar_entidades(texto: str) -> list:
    """Entidades completas que contiene un ``entities.json`` invalido.

    Recorre el texto y decodifica cada objeto JSON completo de primer nivel
    (``raw_decode``); conserva los que tienen ``id``, ``type``, ``name`` y
    ``properties``. Un
    objeto cortado o roto se salta sin perder los siguientes. Si el contenido
    es un unico objeto JSON valido (no una lista), se acepta si es una entidad.
    Ante ids repetidos se queda la ultima aparicion.
    """
    decoder = json.JSONDecoder()
    recuperadas: Dict[str, dict] = {}
    pos = 0
    largo = len(texto)
    while True:
        pos = texto.find("{", pos)
        if pos < 0 or pos >= largo:
            break
        try:
            valor, fin = decoder.raw_decode(texto, pos)
        except (json.JSONDecodeError, ValueError):
            pos += 1
            continue
        if _es_entidad_recuperable(valor):
            recuperadas[valor["id"]] = valor
            pos = fin
        else:
            # Objeto valido que no es una entidad: puede ser un contenedor
            # ({"entities": [...]}); se buscan entidades dentro.
            pos += 1
    return list(recuperadas.values())

class MemoryType(Enum):
    """Tipos de memoria en el sistema mejorado."""

    CONVERSATIONAL = "conversational"
    DOMAIN_KNOWLEDGE = "domain_knowledge"
    ENTITIES = "entities"
    APPLICATIONS = "applications"
    STATE = "state"
    PLANS = "plans"
    EXECUTIONS = "executions"
    LEARNING_STATS = "learning_stats"
    RELATIONSHIPS = "relationships"
    PREFERENCES = "preferences"


@dataclass
class Entity:
    """Entidad mejorada para memoria de dominio (FASE 5)."""

    id: str
    type: str
    name: str
    properties: Dict[str, Any]
    created_at: str
    updated_at: str
    metadata: Optional[Dict[str, Any]] = None
    aliases: List[str] = field(default_factory=list)
    confidence: float = 1.0
    tags: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Convierte a diccionario."""
        data = asdict(self)
        data["created_at"] = self.created_at
        data["updated_at"] = self.updated_at
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Entity":
        """Crea desde diccionario."""
        # Copia completa: la entidad no comparte ``properties`` ni ``aliases``
        # con el diccionario de origen (que suele ser la cache de memoria).
        data = copy.deepcopy(data)
        if "created_at" not in data:
            data["created_at"] = datetime.now().isoformat()
        if "updated_at" not in data:
            data["updated_at"] = datetime.now().isoformat()
        if "aliases" not in data:
            data["aliases"] = []
        if "confidence" not in data:
            data["confidence"] = 1.0
        if "tags" not in data:
            data["tags"] = []
        return cls(**data)

    def matches_query(self, query: str) -> bool:
        """Verifica si la entidad coincide con una busqueda."""
        query_lower = query.lower()
        # Un registro con ``name``, ``aliases`` o ``properties`` nulos no rompe la busqueda.
        return (
            query_lower in str(self.name or "").lower()
            or any(query_lower in str(alias).lower() for alias in self.aliases or [])
            or any(query_lower in str(tag).lower() for tag in self.tags or [])
            or any(query_lower in str(v).lower() for v in (self.properties or {}).values())
        )


@dataclass
class ConversationalMemory:
    """Memoria conversacional mejorada."""

    id: str
    message: str
    response: str
    timestamp: str
    context: Optional[Dict[str, Any]] = None
    intent: Optional[str] = None
    entities: List[str] = field(default_factory=list)
    confidence: float = 1.0
    execution_time: float = 0.0
    success: Optional[bool] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convierte a diccionario."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ConversationalMemory":
        """Crea desde diccionario."""
        data = data.copy()
        if "entities" not in data:
            data["entities"] = []
        return cls(**data)


@dataclass
class WorldState:
    """Estado del mundo mejorado (FASE 3)."""

    timestamp: float
    applications: Dict[str, Dict[str, Any]]
    ui_elements: Dict[str, Dict[str, Any]]
    system_info: Dict[str, Any]
    constraints: List[str]
    last_actions: List[str]
    active_goals: List[str]

    def to_dict(self) -> Dict[str, Any]:
        """Convierte a diccionario."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WorldState":
        """Crea desde diccionario."""
        return cls(**data)

    def get_application_state(self, app_name: str) -> Dict[str, Any]:
        """Obtiene el estado de una aplicacion especifica."""
        return self.applications.get(app_name, {})

    def get_ui_element_state(self, element_name: str) -> Dict[str, Any]:
        """Obtiene el estado de un elemento UI especifico."""
        return self.ui_elements.get(element_name, {})


@dataclass
class Plan:
    """Plan de ejecucion (FASE 6-7)."""

    id: str
    goal: str
    nodes: List[Dict[str, Any]]
    created_at: str
    updated_at: str
    status: str = "pending"
    execution_time: float = 0.0
    success: Optional[bool] = None
    cost: float = 0.0
    heuristic_value: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convierte a diccionario."""
        data = asdict(self)
        data["created_at"] = self.created_at
        data["updated_at"] = self.updated_at
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Plan":
        """Crea desde diccionario."""
        data = data.copy()
        if "created_at" not in data:
            data["created_at"] = datetime.now().isoformat()
        if "updated_at" not in data:
            data["updated_at"] = datetime.now().isoformat()
        if "nodes" not in data:
            data["nodes"] = []
        return cls(**data)


@dataclass
class ExecutionRecord:
    """Registro de ejecucion para aprendizaje (FASE 18)."""

    id: str
    plan_id: str
    action_name: str
    parameters: Dict[str, Any]
    start_time: str
    end_time: str
    success: bool
    execution_time: float
    error: Optional[str] = None
    retries: int = 0
    alternatives_tried: List[str] = field(default_factory=list)
    context: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convierte a diccionario."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExecutionRecord":
        """Crea desde diccionario."""
        data = data.copy()
        if "alternatives_tried" not in data:
            data["alternatives_tried"] = []
        if "context" not in data:
            data["context"] = {}
        return cls(**data)


@dataclass
class LearningStat:
    """Estadistica de aprendizaje (FASE 18)."""

    action_name: str
    total_executions: int = 0
    successful_executions: int = 0
    average_execution_time: float = 0.0
    success_rate: float = 0.0
    last_updated: str = ""

    def update(self, success: bool, execution_time: float) -> None:
        """Actualiza estadisticas con nueva ejecucion."""
        self.total_executions += 1

        if success:
            self.successful_executions += 1

        if self.total_executions == 1:
            self.average_execution_time = execution_time
        else:
            self.average_execution_time = (
                self.average_execution_time * (self.total_executions - 1)
                + execution_time
            ) / self.total_executions

        self.success_rate = (
            self.successful_executions / self.total_executions
            if self.total_executions > 0
            else 0.0
        )

        self.last_updated = datetime.now().isoformat()


@dataclass
class UserPreference:
    """Preferencia de usuario (SUBFASE 5.4)."""

    user_id: str
    preference_type: str
    preference_key: str
    preference_value: Any
    confidence: float = 1.0
    created_at: str = ""
    updated_at: str = ""
    context: Optional[Dict[str, Any]] = None
    usage_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        """Convierte a diccionario."""
        data = asdict(self)
        data["created_at"] = self.created_at
        data["updated_at"] = self.updated_at
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "UserPreference":
        """Crea desde diccionario."""
        data = data.copy()
        if "created_at" not in data:
            data["created_at"] = datetime.now().isoformat()
        if "updated_at" not in data:
            data["updated_at"] = datetime.now().isoformat()
        if "context" not in data:
            data["context"] = {}
        if "usage_count" not in data:
            data["usage_count"] = 0
        return cls(**data)


@dataclass
class EntityAttribute:
    """Atributo extendido de entidad (SUBFASE 5.4)."""

    entity_id: str
    attribute_name: str
    attribute_value: Any
    attribute_type: str = "string"
    source: str = "system"
    confidence: float = 1.0
    created_at: str = ""
    updated_at: str = ""
    metadata: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convierte a diccionario."""
        data = asdict(self)
        data["created_at"] = self.created_at
        data["updated_at"] = self.updated_at
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EntityAttribute":
        """Crea desde diccionario."""
        data = data.copy()
        if "created_at" not in data:
            data["created_at"] = datetime.now().isoformat()
        if "updated_at" not in data:
            data["updated_at"] = datetime.now().isoformat()
        if "metadata" not in data:
            data["metadata"] = {}
        return cls(**data)


class MemoryStorage(ABC):
    """Interfaz abstracta para almacenamiento de memoria."""

    @abstractmethod
    def save(self, data: Any, memory_type: MemoryType) -> bool:
        """Guarda datos."""
        pass

    @abstractmethod
    def load(self, memory_type: MemoryType) -> Any:
        """Carga datos."""
        pass

    @abstractmethod
    def exists(self, memory_type: MemoryType) -> bool:
        """Verifica si existe."""
        pass


class JSONStorage(MemoryStorage):
    """Almacenamiento en archivos JSON con manejo avanzado."""

    def __init__(self, base_path: Union[str, Path]):
        self.base_path = Path(base_path)

        # Una ruta de fichero indica su carpeta, exista ya o no: tomarla por
        # carpeta creaba ``data/prediction_memory.json/`` en un equipo limpio y la
        # memoria predictiva ya no podia guardarse. Una carpeta creada asi antes
        # se sigue usando: puede tener el historial.
        if self.base_path.is_file() or (
            self.base_path.suffix.lower() == ".json" and not self.base_path.is_dir()
        ):
            self.base_path = self.base_path.parent

        self.base_path.mkdir(parents=True, exist_ok=True)

        self.file_mapping = {
            MemoryType.CONVERSATIONAL: "conversational_memory.json",
            MemoryType.DOMAIN_KNOWLEDGE: "domain_knowledge.json",
            MemoryType.ENTITIES: "entities.json",
            MemoryType.APPLICATIONS: "applications.json",
            MemoryType.STATE: "world_state.json",
            MemoryType.PLANS: "plans.json",
            MemoryType.EXECUTIONS: "executions.json",
            MemoryType.LEARNING_STATS: "learning_stats.json",
            MemoryType.RELATIONSHIPS: "relationships.json",
            MemoryType.PREFERENCES: "user_preferences.json",
        }

    def get_file_path(self, memory_type: MemoryType) -> Path:
        """Obtiene la ruta del archivo para un tipo de memoria."""
        return self.base_path / self.file_mapping[memory_type]

    def save(self, data: Any, memory_type: MemoryType) -> bool:
        """Guarda datos en archivo JSON con manejo inteligente."""
        try:
            file_path = self.get_file_path(memory_type)
            file_path.parent.mkdir(parents=True, exist_ok=True)

            existing_data = self._load_existing_data(file_path)
            if existing_data is None and not self._keep_unreadable_copy(file_path):
                logger.error(f"Error guardando {memory_type.value} en {file_path}: "
                    "el fichero actual es ilegible y no se pudo copiar aparte")
                return False
            processed_data = self._process_data_for_save(
                data,
                existing_data,
                memory_type,
            )
            self._write_json_atomic(file_path, processed_data)
            return True

        except Exception as e:
            logger.error(f"Error guardando {memory_type.value} en {file_path}: {e}")
            return False

    def replace(self, data: Any, memory_type: MemoryType) -> bool:
        """Escribe ``data`` tal cual, sin fusionarlo con lo guardado.

        ``save`` anade a las listas y actualiza los diccionarios existentes; esto
        sustituye el contenido (vaciar una memoria).
        """
        file_path = self.get_file_path(memory_type)
        try:
            file_path.parent.mkdir(parents=True, exist_ok=True)
            self._write_json_atomic(file_path, data)
            return True
        except Exception as e:
            logger.error(f"Error guardando {memory_type.value} en {file_path}: {e}")
            return False

    @staticmethod
    def _write_json_atomic(file_path: Path, data: Any) -> None:
        """Escribe en un temporal del mismo directorio y lo cambia por ``file_path``.

        Una interrupcion a mitad deja el fichero anterior intacto, nunca uno
        truncado. Si algo falla, el temporal se borra y la excepcion sigue.
        """
        tmp_path = file_path.with_name(f"{file_path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(
                    data,
                    f,
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
                f.flush()
                os.fsync(f.fileno())
            replace_file(tmp_path, file_path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    @staticmethod
    def _keep_unreadable_copy(file_path: Path) -> bool:
        """Antes de escribir sobre un fichero ilegible se guarda una copia exacta.

        Devuelve False solo si habia contenido y no se pudo copiar: entonces no
        se debe escribir encima (se perderia sin remedio).
        """
        if not file_path.exists():
            return True
        contenido = file_path.read_bytes()
        if not contenido.strip():
            return True
        return MemoryManager._respaldar_fichero_corrupto(file_path, contenido) is not None

    def _load_existing_data(self, file_path: Path) -> Any:
        """Carga datos existentes del archivo."""
        if not file_path.exists():
            return None

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError):
            # Bytes que no son UTF-8 tambien son un fichero ilegible: se aparta su copia y se sigue.
            return None

    def _process_data_for_save(
        self,
        new_data: Any,
        existing_data: Any,
        memory_type: MemoryType,
    ) -> Any:
        """Procesa datos segun el tipo de memoria."""
        if memory_type == MemoryType.CONVERSATIONAL:
            if not isinstance(existing_data, list):
                existing_data = []

            if isinstance(new_data, ConversationalMemory):
                existing_data.append(new_data.to_dict())

            elif isinstance(new_data, list):
                existing_data.extend(
                    [
                        item.to_dict()
                        if isinstance(item, ConversationalMemory)
                        else item
                        for item in new_data
                    ]
                )

            # Son frases del usuario y el fichero se reescribe entero cada vez: solo las ultimas.
            return existing_data[-MAX_CONVERSATIONAL_RECORDS:]

        elif memory_type == MemoryType.ENTITIES:
            if not isinstance(existing_data, list):
                existing_data = []

            if isinstance(new_data, Entity):
                items = [new_data.to_dict()]
            elif isinstance(new_data, dict):
                items = [new_data]
            elif isinstance(new_data, list):
                items = []
                for item in new_data:
                    if isinstance(item, Entity):
                        items.append(item.to_dict())
                    elif isinstance(item, dict):
                        items.append(item)
            else:
                items = []

            for entity_dict in items:
                entity_id = entity_dict.get("id") if isinstance(entity_dict, dict) else None
                if entity_id is None:
                    continue
                existing = next(
                    (
                        e
                        for e in existing_data
                        if isinstance(e, dict) and e.get("id") == entity_id
                    ),
                    None,
                )

                if existing:
                    existing_data.remove(existing)

                existing_data.append(entity_dict)

            return existing_data

        elif memory_type == MemoryType.EXECUTIONS:
            if not isinstance(existing_data, list):
                existing_data = []

            if isinstance(new_data, ExecutionRecord):
                existing_data.append(new_data.to_dict())

            elif isinstance(new_data, list):
                existing_data.extend(
                    [
                        item.to_dict() if isinstance(item, ExecutionRecord) else item
                        for item in new_data
                    ]
                )

            return existing_data

        elif memory_type == MemoryType.LEARNING_STATS:
            if not isinstance(existing_data, dict):
                existing_data = {}

            if isinstance(new_data, LearningStat):
                existing_data[new_data.action_name] = new_data.__dict__

            elif isinstance(new_data, dict):
                existing_data.update(new_data)

            return existing_data

        elif memory_type == MemoryType.PREFERENCES:
            if not isinstance(existing_data, dict):
                existing_data = {}

            if isinstance(new_data, UserPreference):
                key = (
                    f"{new_data.user_id}_"
                    f"{new_data.preference_type}_"
                    f"{new_data.preference_key}"
                )
                existing_data[key] = new_data.to_dict()

            elif isinstance(new_data, dict):
                existing_data.update(new_data)

            return existing_data

        elif memory_type == MemoryType.RELATIONSHIPS:
            if not isinstance(existing_data, dict):
                existing_data = {}

            if isinstance(new_data, EntityAttribute):
                key = f"attr_{new_data.entity_id}_{new_data.attribute_name}"
                existing_data[key] = new_data.to_dict()

            elif isinstance(new_data, dict):
                existing_data.update(new_data)

            return existing_data

        else:
            return new_data if new_data is not None else existing_data

    def load(self, memory_type: MemoryType) -> Any:
        """Carga datos desde archivo JSON."""
        try:
            file_path = self.get_file_path(memory_type)

            if not file_path.exists():
                logger.info(f"Archivo no existe, usando valor por defecto para "
                    f"{memory_type.value}")
                return self._get_default_value(memory_type)

            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            return data

        except json.JSONDecodeError as e:
            logger.warning(f"JSON invalido en {file_path} para {memory_type.value}: "
                f"{e}. Usando valor por defecto.")
            return self._get_default_value(memory_type)

        except Exception as e:
            logger.error(f"Error inesperado cargando {memory_type.value} desde "
                f"{file_path}: {e}")
            return self._get_default_value(memory_type)

    def _get_default_value(self, memory_type: MemoryType) -> Any:
        """Obtiene valor por defecto para un tipo de memoria."""
        defaults = {
            MemoryType.CONVERSATIONAL: [],
            MemoryType.DOMAIN_KNOWLEDGE: {},
            MemoryType.ENTITIES: [],
            MemoryType.APPLICATIONS: {},
            MemoryType.STATE: {},
            MemoryType.PLANS: [],
            MemoryType.EXECUTIONS: [],
            MemoryType.LEARNING_STATS: {},
            MemoryType.RELATIONSHIPS: {},
            MemoryType.PREFERENCES: {},
        }
        return defaults.get(memory_type, [])

    def exists(self, memory_type: MemoryType) -> bool:
        """Verifica si el archivo existe."""
        return self.get_file_path(memory_type).exists()


def _seed_entities() -> List[Dict[str, Any]]:
    """Aplicaciones, paginas y streamers que JARVIS conoce sin que nadie se los ensene.

    ``data/knowledge/catalogo_inicial.json`` viaja con el codigo y solo se lee:
    lo que el usuario cambia se guarda en ``data/memory/entities.json`` y manda.
    """
    path = get_project_root() / "data" / "knowledge" / SEED_CATALOG_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("No se pudo leer el catalogo inicial %s: %s", path.name, exc)
        return []
    return [entity for entity in data if isinstance(entity, dict) and entity.get("id")] if isinstance(data, list) else []


class MemoryManager:
    """Gestor de memoria mejorado con cache y soporte completo para arquitectura."""

    def __init__(self, storage_path: Optional[Union[str, Path]] = None):
        # La semilla completa el catalogo del usuario, no un almacen con ruta propia.
        self._seed = _seed_entities() if storage_path is None else []
        if storage_path is None:
            storage_path = get_project_root() / "data" / "memory"

        self.storage = JSONStorage(storage_path)
        self.cache = {}
        self.cache_lock = threading.Lock()
        self._cache_ttl = 300

        self._warm_cache()

    def _warm_cache(self) -> None:
        """Inicializa el cache con datos frecuentes."""
        try:
            self._entities_data()

            world_state_data = self.storage.load(MemoryType.STATE)
            self._update_cache(
                "world_state",
                world_state_data if world_state_data is not None else {},
                MemoryType.STATE,
            )

            domain_data = self.storage.load(MemoryType.DOMAIN_KNOWLEDGE)
            self._update_cache(
                "domain_knowledge",
                domain_data if domain_data is not None else {},
                MemoryType.DOMAIN_KNOWLEDGE,
            )

        except Exception as e:
            logger.error(f"Error inicializando cache: {e}")

    def _get_from_cache(
        self,
        key: str,
        memory_type: MemoryType,
    ) -> Any:
        """Obtiene datos del cache si estan frescos."""
        with self.cache_lock:
            if key in self.cache:
                cache_entry = self.cache[key]

                if time.time() - cache_entry["timestamp"] < self._cache_ttl:
                    return cache_entry["data"]

                del self.cache[key]

        return None

    def _update_cache(
        self,
        key: str,
        data: Any,
        memory_type: MemoryType,
    ) -> None:
        """Actualiza el cache con nuevos datos."""
        with self.cache_lock:
            self.cache[key] = {
                "data": data,
                "timestamp": time.time(),
                "memory_type": memory_type,
            }

    def save_entity(self, entity: Entity) -> bool:
        """Guarda una entidad en la memoria de dominio.

        Es resiliente ante un ``entities.json`` corrupto sin perder datos
        correctos: si el fichero no es una lista JSON valida, guarda una copia
        exacta del original (``entities.json.corrupto-<fecha>``), recupera todas
        las entidades completas que contenga (``_recuperar_entidades``) y escribe
        una lista valida con ellas y la entidad nueva. Si no se puede hacer la
        copia, no escribe nada y retorna False. La escritura es atomica
        (``_escribir_entidades_atomico``) y el upsert actua por ID estable sin
        duplicar.
        """
        try:
            entities_path = self.storage.get_file_path(MemoryType.ENTITIES)

            # Leer las entidades existentes si el fichero existe.
            existing_entities: list = []
            if entities_path.exists():
                raw_bytes = entities_path.read_bytes()
                raw = raw_bytes.decode("utf-8", errors="replace")
                parsed: Any = None
                valido = False
                if not raw.strip():
                    # Fichero vacio: lista vacia, nada que perder.
                    valido = True
                    parsed = []
                else:
                    try:
                        parsed = json.loads(raw)
                        valido = isinstance(parsed, list)
                    except (json.JSONDecodeError, ValueError):
                        valido = False
                if valido:
                    existing_entities = parsed
                else:
                    respaldo = self._respaldar_fichero_corrupto(entities_path, raw_bytes)
                    if respaldo is None:
                        logger.error(f"entities.json no es una lista JSON valida en {entities_path} "
                            f"y no se pudo copiar; no se escribe id={entity.id}")
                        return False
                    existing_entities = _recuperar_entidades(raw)
                    logger.warning(f"entities.json no era una lista JSON valida en {entities_path}; "
                        f"copia del original en {respaldo.name}; se recuperan "
                        f"{len(existing_entities)} entidades y se anade id={entity.id}")

            # Upsert por ID estable: actualiza si ya existe, anade si no.
            existing_index = None
            for i, existing in enumerate(existing_entities):
                if isinstance(existing, dict) and existing.get("id") == entity.id:
                    existing_index = i
                    break

            entity.updated_at = datetime.now().isoformat()
            entity_dict = entity.to_dict()

            if existing_index is not None:
                existing_entities[existing_index] = entity_dict
            else:
                existing_entities.append(entity_dict)

            result = self._escribir_entidades_atomico(entities_path, existing_entities)

            # La cache solo refleja lo que de verdad quedo en disco: si la
            # escritura falla, la entidad no aparece como guardada.
            if result:
                self._update_cache(
                    "entities",
                    self._with_seed(existing_entities),
                    MemoryType.ENTITIES,
                )

            return result

        except Exception as e:
            logger.error(f"Error en save_entity guardando id={entity.id} en disco: {e}")
            return False

    @staticmethod
    def _respaldar_fichero_corrupto(file_path: Path, contenido: bytes) -> Optional[Path]:
        """Copia exacta de un ``entities.json`` invalido junto al original.

        Nunca sobrescribe una copia anterior. Retorna la ruta de la copia o
        None si no se pudo escribir.
        """
        sello = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        destino = file_path.with_name(f"{file_path.name}.corrupto-{sello}")
        try:
            with open(destino, "xb") as f:
                f.write(contenido)
                f.flush()
                os.fsync(f.fileno())
            return destino
        except OSError as exc:
            logger.error(f"No se pudo copiar {file_path} a {destino}: {exc}")
            return None

    def _escribir_entidades_atomico(self, file_path: Path, entities: list) -> bool:
        """
        Escribe la lista de entidades de forma atomica en `file_path`.

        Serializa a un archivo temporal en el mismo directorio y lo reemplaza
        con `replace_file` (atomico en el mismo volumen), de modo que una
        interrupcion no deje `entities.json` truncado ni corrupto. Retorna True
        si se escribio correctamente, False en caso de error.
        """
        try:
            file_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_nombre = tempfile.mkstemp(
                dir=str(file_path.parent),
                prefix=file_path.name + ".",
                suffix=".tmp",
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(
                        entities,
                        f,
                        ensure_ascii=False,
                        indent=2,
                        default=str,
                    )
                    f.flush()
                    os.fsync(f.fileno())
                replace_file(tmp_nombre, file_path)
                return True
            except Exception:
                try:
                    os.unlink(tmp_nombre)
                except OSError:
                    pass
                raise
        except (OSError, PermissionError, ValueError, TypeError) as e:
            logger.error(f"Error en save_entity escribiendo entidades de forma atomica en {file_path}: {e}")
            return False

    def _with_seed(self, entities: Any) -> Any:
        """``entities`` mas las del catalogo inicial cuyo id no este guardado."""
        if not self._seed or not isinstance(entities, list):
            return entities
        saved = {entity.get("id") for entity in entities if isinstance(entity, dict)}
        return entities + [entity for entity in self._seed if entity["id"] not in saved]

    def _entities_data(self) -> Any:
        """Entidades guardadas y las del catalogo inicial que falten, desde la cache si esta fresca."""
        cached_data = self._get_from_cache("entities", MemoryType.ENTITIES)
        if cached_data is not None:
            return cached_data
        entities_data = self._with_seed(self.storage.load(MemoryType.ENTITIES))
        self._update_cache("entities", entities_data if entities_data is not None else [], MemoryType.ENTITIES)
        return entities_data

    def get_entity(self, entity_id: str) -> Optional[Entity]:
        """Obtiene una entidad por su ID."""
        entities_data = self._entities_data()

        if not isinstance(entities_data, list):
            return None

        for entity_data in entities_data:
            if isinstance(entity_data, dict) and entity_data.get("id") == entity_id:
                try:
                    return Entity.from_dict(entity_data)
                except Exception as exc:
                    logger.warning(f"Entidad invalida no puede reconstruirse en get_entity (id={entity_id}): {exc}")
                    return None

        return None

    def get_entities_by_type(self, entity_type: str) -> List[Entity]:
        """Obtiene todas las entidades de un tipo especifico."""
        try:
            entities_data = self._entities_data()

            if not isinstance(entities_data, list):
                logger.warning(f"Datos de entidades no son una lista (tipo={type(entities_data).__name__}), "
                    f"usando [] para filtro tipo='{entity_type}'")
                entities_data = []

            entities = []

            for entity_data in entities_data:
                if (
                    isinstance(entity_data, dict)
                    and entity_data.get("type") == entity_type
                ):
                    try:
                        entities.append(Entity.from_dict(entity_data))
                    except Exception as exc:
                        logger.warning(f"Entidad invalida omitida en get_entities_by_type (id={entity_data.get('id', '?')}) "
                            f"al cargar tipo '{entity_type}': {exc}")

            return entities

        except Exception as e:
            logger.error(f"Error en get_entities_by_type(type='{entity_type}'): {e}")
            return []

    def find_entities(
        self,
        query: str = "",
        entity_type: Optional[str] = None,
    ) -> List[Entity]:
        """Busca entidades por texto en nombre, aliases, tags y propiedades."""
        entities_data = self._entities_data()

        if not isinstance(entities_data, list):
            return []

        matching_entities = []
        query_lower = (query or "").strip().lower()

        for entity_data in entities_data:
            if isinstance(entity_data, dict):
                try:
                    entity = Entity.from_dict(entity_data)
                except Exception as exc:
                    logger.warning(f"Entidad invalida omitida en find_entities "
                        f"(id={entity_data.get('id', '?')}): {exc}")
                    continue

                if entity_type and entity.type != entity_type:
                    continue

                if not query_lower:
                    matching_entities.append(entity)
                    continue

                if entity.matches_query(query_lower):
                    matching_entities.append(entity)

        return matching_entities

    def find_entities_by_property(
        self,
        property_name: str,
        property_value: Any,
    ) -> List[Entity]:
        """Busca entidades por propiedad especifica."""
        entities_data = self._entities_data()

        if not isinstance(entities_data, list):
            return []

        entities = []

        for entity_data in entities_data:
            properties = entity_data.get("properties") if isinstance(entity_data, dict) else None
            if (
                isinstance(properties, dict)
                and property_name in properties
                and properties[property_name] == property_value
            ):
                try:
                    entities.append(Entity.from_dict(entity_data))
                except Exception as exc:
                    logger.warning(f"Entidad invalida omitida en find_entities_by_property "
                        f"(id={entity_data.get('id', '?')}): {exc}")

        return entities

    def add_conversational_memory(
        self,
        message: str,
        response: str,
        context: Optional[Dict[str, Any]] = None,
        intent: Optional[str] = None,
        entities: Optional[List[str]] = None,
        success: Optional[bool] = None,
        execution_time: float = 0.0,
        confidence: float = 1.0,
    ) -> bool:
        """Anade un registro mejorado a la memoria conversacional."""
        try:
            memory_id = f"conv_{datetime.now().timestamp()}"

            memory = ConversationalMemory(
                id=memory_id,
                message=without_dictation(message),
                response=response,
                timestamp=datetime.now().isoformat(),
                context=context,
                intent=intent,
                entities=entities or [],
                success=success,
                execution_time=execution_time,
                confidence=confidence,
            )

            return self.storage.save(
                memory,
                MemoryType.CONVERSATIONAL,
            )

        except Exception as e:
            logger.error(f"Error en add_conversational_memory: {e}")
            return False

    def get_conversational_memory(
        self,
        limit: int = 50,
        intent: Optional[str] = None,
    ) -> List[ConversationalMemory]:
        """Obtiene la memoria conversacional con filtros."""
        try:
            memories_data = self.storage.load(MemoryType.CONVERSATIONAL)

            if not isinstance(memories_data, list):
                return []

            memories = []

            for memory_data in memories_data[-limit:]:
                if isinstance(memory_data, dict):
                    memory = ConversationalMemory.from_dict(memory_data)

                    if intent and memory.intent != intent:
                        continue

                    memories.append(memory)

            return memories

        except Exception as e:
            logger.error(f"Error en get_conversational_memory: {e}")
            return []

    def save_world_state(
        self,
        state: Union[WorldState, Dict[str, Any]],
    ) -> bool:
        """Guarda el estado actual del mundo."""
        try:
            if isinstance(state, dict):
                world_state = WorldState.from_dict(state)
            else:
                world_state = state

            result = self.storage.save(
                world_state.to_dict(),
                MemoryType.STATE,
            )

            if result:
                # Sin guardar no se cachea: se veria durante minutos un estado que no esta en disco.
                self._update_cache(
                    "world_state",
                    world_state.to_dict(),
                    MemoryType.STATE,
                )

            return result

        except Exception as e:
            logger.error(f"Error en save_world_state: {e}")
            return False

    def get_world_state(self) -> WorldState:
        """Obtiene el estado actual del mundo."""
        try:
            cached_data = self._get_from_cache(
                "world_state",
                MemoryType.STATE,
            )

            if cached_data:
                return WorldState.from_dict(cached_data)

            state_data = self.storage.load(MemoryType.STATE)
            if not state_data:
                return self._empty_world_state()  # todavia no se ha guardado ninguno
            world_state = WorldState.from_dict(state_data)

            self._update_cache(
                "world_state",
                state_data,
                MemoryType.STATE,
            )

            return world_state

        except Exception as e:
            logger.error(f"Error en get_world_state: {e}")
            return self._empty_world_state()

    @staticmethod
    def _empty_world_state() -> WorldState:
        return WorldState(
            timestamp=time.time(),
            applications={},
            ui_elements={},
            system_info={},
            constraints=[],
            last_actions=[],
            active_goals=[],
        )

    def update_world_state(self, key: str, value: Any) -> bool:
        """Actualiza una propiedad del estado del mundo."""
        try:
            state = self.get_world_state()

            if key.startswith("app_"):
                app_name = key[4:]

                if app_name not in state.applications:
                    state.applications[app_name] = {}

                state.applications[app_name].update(value)

            elif key.startswith("ui_"):
                element_name = key[3:]

                if element_name not in state.ui_elements:
                    state.ui_elements[element_name] = {}

                state.ui_elements[element_name].update(value)

            elif key in ["constraints", "last_actions", "active_goals"]:
                if not isinstance(value, list):
                    value = [value]

                setattr(state, key, value)

            else:
                state.system_info[key] = value

            state.timestamp = time.time()
            return self.save_world_state(state)

        except Exception as e:
            logger.error(f"Error en update_world_state: {e}")
            return False

    def save_plan(self, plan: Plan) -> bool:
        """Guarda un plan."""
        try:
            plans = self.storage.load(MemoryType.PLANS)

            if not isinstance(plans, list):
                plans = []

            existing_index = None

            for i, existing in enumerate(plans):
                if isinstance(existing, dict) and existing.get("id") == plan.id:
                    existing_index = i
                    break

            if existing_index is not None:
                plans[existing_index] = plan.to_dict()
            else:
                plans.append(plan.to_dict())

            return self.storage.save(
                plans,
                MemoryType.PLANS,
            )

        except Exception as e:
            logger.error(f"Error en save_plan: {e}")
            return False

    def get_plan(self, plan_id: str) -> Optional[Plan]:
        """Obtiene un plan por su ID."""
        try:
            plans_data = self.storage.load(MemoryType.PLANS)

            if not isinstance(plans_data, list):
                return None

            for plan_data in plans_data:
                if isinstance(plan_data, dict) and plan_data.get("id") == plan_id:
                    return Plan.from_dict(plan_data)

            return None

        except Exception as e:
            logger.error(f"Error en get_plan: {e}")
            return None

    def save_execution_record(
        self,
        record: ExecutionRecord,
    ) -> bool:
        """Guarda un registro de ejecucion."""
        try:
            # ``save`` anade el registro a la lista guardada; pasarle la lista
            # entera la duplicaba en cada llamada.
            return self.storage.save(
                record,
                MemoryType.EXECUTIONS,
            )

        except Exception as e:
            logger.error(f"Error en save_execution_record: {e}")
            return False

    def update_learning_stats(
        self,
        action_name: str,
        success: bool,
        execution_time: float,
    ) -> bool:
        """Actualiza estadisticas de aprendizaje para una accion."""
        try:
            stats_data = self.storage.load(MemoryType.LEARNING_STATS)

            if not isinstance(stats_data, dict):
                stats_data = {}

            if action_name not in stats_data:
                stats_data[action_name] = {
                    "action_name": action_name,
                    "total_executions": 0,
                    "successful_executions": 0,
                    "average_execution_time": 0.0,
                    "success_rate": 0.0,
                    "last_updated": datetime.now().isoformat(),
                }

            stat = LearningStat(**stats_data[action_name])
            stat.update(success, execution_time)
            stats_data[action_name] = stat.__dict__

            return self.storage.save(
                stats_data,
                MemoryType.LEARNING_STATS,
            )

        except Exception as e:
            logger.error(f"Error en update_learning_stats: {e}")
            return False

    def get_learning_stats(
        self,
        action_name: Optional[str] = None,
    ) -> Union[LearningStat, Dict[str, LearningStat]]:
        """Obtiene estadisticas de aprendizaje."""
        try:
            stats_data = self.storage.load(MemoryType.LEARNING_STATS)

            if not isinstance(stats_data, dict):
                return {}

            if action_name:
                if action_name in stats_data:
                    return LearningStat(**stats_data[action_name])

                return None

            return {name: LearningStat(**data) for name, data in stats_data.items()}

        except Exception as e:
            logger.error(f"Error en get_learning_stats: {e}")
            return {}

    def clear_memory(
        self,
        memory_type: Optional[MemoryType] = None,
    ) -> bool:
        """Vacia la memoria indicada o, sin argumento, toda menos el catalogo.

        ``entities.json`` es el catalogo de entidades y aplicaciones: no tiene
        contrato de borrado y nunca se vacia desde aqui.
        """
        try:
            if memory_type == MemoryType.ENTITIES:
                logger.warning("clear_memory no vacia el catalogo de entidades")
                return False
            if memory_type:
                default_value = self.storage._get_default_value(memory_type)

                result = self.storage.replace(
                    default_value,
                    memory_type,
                )

                with self.cache_lock:
                    keys_to_remove = [
                        k
                        for k, v in self.cache.items()
                        if v["memory_type"] == memory_type
                    ]

                    for key in keys_to_remove:
                        del self.cache[key]

                return result

            cleared = True
            for mem_type in MemoryType:
                if mem_type != MemoryType.ENTITIES:
                    # Se vacian todas aunque una falle.
                    cleared = self.storage.replace(self.storage._get_default_value(mem_type), mem_type) and cleared

            with self.cache_lock:
                self.cache.clear()

            return cleared

        except Exception as e:
            logger.error(f"Error en clear_memory: {e}")
            return False

    def get_memory_stats(self) -> Dict[str, Any]:
        """Obtiene estadisticas detalladas de la memoria."""
        try:
            stats = {}

            for memory_type in MemoryType:
                try:
                    data = self.storage.load(memory_type)

                    if data is None:
                        stats[memory_type.value] = 0
                    elif isinstance(data, list):
                        stats[memory_type.value] = len(data)
                    elif isinstance(data, dict):
                        stats[memory_type.value] = len(data)
                    else:
                        stats[memory_type.value] = 1 if data else 0

                except Exception as e:
                    logger.error(f"Error en get_memory_stats: {e}")
                    stats[memory_type.value] = 0

            with self.cache_lock:
                stats["cache_entries"] = len(self.cache)
                stats["cache_memory_usage"] = sum(
                    len(str(entry["data"])) for entry in self.cache.values()
                )

            return stats

        except Exception as e:
            logger.error(f"Error en get_memory_stats: {e}")
            return {}

    def save_user_preference(
        self,
        preference: UserPreference,
    ) -> bool:
        """Guarda una preferencia de usuario."""
        try:
            preferences_data = self.storage.load(MemoryType.PREFERENCES)

            if not isinstance(preferences_data, dict):
                preferences_data = {}

            preference_key = (
                f"{preference.user_id}_"
                f"{preference.preference_type}_"
                f"{preference.preference_key}"
            )

            # ``usage_count`` lo lleva quien actualiza o aprende: aqui no se toca
            # (antes se sumaba un uso tambien al guardar un fallo).
            preference.updated_at = datetime.now().isoformat()
            preferences_data[preference_key] = preference.to_dict()

            result = self.storage.save(
                preferences_data,
                MemoryType.PREFERENCES,
            )

            # La cache solo refleja lo que quedo en disco.
            if result:
                self._update_cache(
                    "preferences",
                    preferences_data,
                    MemoryType.PREFERENCES,
                )

            return result

        except Exception as e:
            logger.error(f"Error en save_user_preference: {e}")
            return False

    def get_user_preference(
        self,
        user_id: str,
        preference_type: str,
        preference_key: str,
    ) -> Optional[UserPreference]:
        """Obtiene una preferencia especifica del usuario."""
        try:
            cached_data = self._get_from_cache(
                "preferences",
                MemoryType.PREFERENCES,
            )

            if cached_data:
                preferences_data = cached_data
            else:
                preferences_data = self.storage.load(MemoryType.PREFERENCES)
                self._update_cache(
                    "preferences",
                    preferences_data,
                    MemoryType.PREFERENCES,
                )

            if not isinstance(preferences_data, dict):
                return None

            preference_key_full = f"{user_id}_{preference_type}_{preference_key}"

            if preference_key_full in preferences_data:
                return UserPreference.from_dict(preferences_data[preference_key_full])

            return None

        except Exception as e:
            logger.error(f"Error en get_user_preference: {e}")
            return None

    def get_user_preferences(
        self,
        user_id: str,
        preference_type: Optional[str] = None,
    ) -> List[UserPreference]:
        """Obtiene todas las preferencias de un usuario."""
        try:
            cached_data = self._get_from_cache(
                "preferences",
                MemoryType.PREFERENCES,
            )

            if cached_data:
                preferences_data = cached_data
            else:
                preferences_data = self.storage.load(MemoryType.PREFERENCES)
                self._update_cache(
                    "preferences",
                    preferences_data,
                    MemoryType.PREFERENCES,
                )

            if not isinstance(preferences_data, dict):
                return []

            preferences = []

            for pref_data in preferences_data.values():
                preference = UserPreference.from_dict(pref_data)
                # Por el campo, no por el prefijo de la clave: "default" no es
                # "default_user".
                if preference.user_id != user_id:
                    continue
                if preference_type and preference.preference_type != preference_type:
                    continue
                preferences.append(preference)

            preferences.sort(
                key=lambda p: (p.usage_count, p.updated_at),
                reverse=True,
            )

            return preferences

        except Exception as e:
            logger.error(f"Error en get_user_preferences: {e}")
            return []

    def update_user_preference(
        self,
        user_id: str,
        preference_type: str,
        preference_key: str,
        value: Any,
        context: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Actualiza o crea una preferencia de usuario."""
        try:
            existing_pref = self.get_user_preference(
                user_id,
                preference_type,
                preference_key,
            )

            if existing_pref:
                existing_pref.preference_value = value
                existing_pref.context = context
                existing_pref.updated_at = datetime.now().isoformat()
                existing_pref.usage_count += 1

                return self.save_user_preference(existing_pref)

            preference = UserPreference(
                user_id=user_id,
                preference_type=preference_type,
                preference_key=preference_key,
                preference_value=value,
                context=context,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
                usage_count=1,
            )

            return self.save_user_preference(preference)

        except Exception as e:
            logger.error(f"Error en update_user_preference: {e}")
            return False

    def learn_user_preference(
        self,
        user_id: str,
        entity_id: str,
        interaction_type: str,
        success: bool = True,
    ) -> bool:
        """Aprende preferencias de usuario basadas en interacciones."""
        try:
            existing_preferences = self.get_user_preferences(
                user_id,
                f"entity_{interaction_type}",
            )

            preference_key = f"entity_{interaction_type}_{entity_id}"

            existing_pref = None

            for pref in existing_preferences:
                if pref.preference_key == preference_key:
                    existing_pref = pref
                    break

            if existing_pref:
                if success:
                    existing_pref.confidence = min(
                        1.0,
                        existing_pref.confidence + 0.05,
                    )
                    existing_pref.usage_count += 1
                else:
                    # Un fallo pesa mas que un acierto: la preferencia deja de
                    # usarse hasta que varios aciertos la recuperen (5.6.6).
                    existing_pref.confidence = max(
                        0.1,
                        existing_pref.confidence - 0.3,
                    )

                existing_pref.updated_at = datetime.now().isoformat()

            else:
                existing_pref = UserPreference(
                    user_id=user_id,
                    preference_type=f"entity_{interaction_type}",
                    preference_key=preference_key,
                    preference_value=entity_id,
                    confidence=0.8 if success else 0.3,
                    context={
                        "interaction_type": interaction_type,
                        "success": success,
                    },
                    usage_count=1 if success else 0,
                )

            return self.save_user_preference(existing_pref)

        except Exception as e:
            logger.error(f"Error en learn_user_preference: {e}")
            return False

    def save_entity_attribute(
        self,
        attribute: EntityAttribute,
    ) -> bool:
        """Guarda un atributo extendido de entidad."""
        try:
            attributes_data = self.storage.load(MemoryType.RELATIONSHIPS)

            if not isinstance(attributes_data, dict):
                attributes_data = {}

            attribute_key = f"attr_{attribute.entity_id}_{attribute.attribute_name}"

            attribute.updated_at = datetime.now().isoformat()
            attributes_data[attribute_key] = attribute.to_dict()

            result = self.storage.save(
                attributes_data,
                MemoryType.RELATIONSHIPS,
            )

            # La cache solo refleja lo que quedo en disco.
            if result:
                self._update_cache(
                    "entity_attributes",
                    attributes_data,
                    MemoryType.RELATIONSHIPS,
                )

            return result

        except Exception as e:
            logger.error(f"Error en save_entity_attribute: {e}")
            return False

    def get_entity_attribute(
        self,
        entity_id: str,
        attribute_name: str,
    ) -> Optional[EntityAttribute]:
        """Obtiene un atributo especifico de una entidad."""
        try:
            cached_data = self._get_from_cache(
                "entity_attributes",
                MemoryType.RELATIONSHIPS,
            )

            if cached_data:
                attributes_data = cached_data
            else:
                attributes_data = self.storage.load(MemoryType.RELATIONSHIPS)
                self._update_cache(
                    "entity_attributes",
                    attributes_data,
                    MemoryType.RELATIONSHIPS,
                )

            if not isinstance(attributes_data, dict):
                return None

            attribute_key = f"attr_{entity_id}_{attribute_name}"

            if attribute_key in attributes_data:
                return EntityAttribute.from_dict(attributes_data[attribute_key])

            return None

        except Exception as e:
            logger.error(f"Error en get_entity_attribute: {e}")
            return None

    def get_entity_attributes(
        self,
        entity_id: str,
    ) -> List[EntityAttribute]:
        """Obtiene todos los atributos extendidos de una entidad."""
        try:
            cached_data = self._get_from_cache(
                "entity_attributes",
                MemoryType.RELATIONSHIPS,
            )

            if cached_data:
                attributes_data = cached_data
            else:
                attributes_data = self.storage.load(MemoryType.RELATIONSHIPS)
                self._update_cache(
                    "entity_attributes",
                    attributes_data,
                    MemoryType.RELATIONSHIPS,
                )

            if not isinstance(attributes_data, dict):
                return []

            attributes = []

            for attr_data in attributes_data.values():
                attribute = EntityAttribute.from_dict(attr_data)
                # Por el campo, no por el prefijo de la clave ("app" no es "app_chrome").
                if attribute.entity_id == entity_id:
                    attributes.append(attribute)

            attributes.sort(
                key=lambda a: a.updated_at,
                reverse=True,
            )

            return attributes

        except Exception as e:
            logger.error(f"Error en get_entity_attributes: {e}")
            return []

    def update_entity_attribute(
        self,
        entity_id: str,
        attribute_name: str,
        value: Any,
        attribute_type: str = "string",
        source: str = "system",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Actualiza o crea un atributo extendido de entidad."""
        try:
            attribute = EntityAttribute(
                entity_id=entity_id,
                attribute_name=attribute_name,
                attribute_value=value,
                attribute_type=attribute_type,
                source=source,
                metadata=metadata,
                created_at=datetime.now().isoformat(),
                updated_at=datetime.now().isoformat(),
            )

            return self.save_entity_attribute(attribute)

        except Exception as e:
            logger.error(f"Error en update_entity_attribute: {e}")
            return False

    def get_entities_by_attribute(
        self,
        attribute_name: str,
        attribute_value: Any,
    ) -> List[Entity]:
        """Busca entidades por atributo y valor."""
        try:
            entities_data = self.storage.load(MemoryType.ENTITIES)

            if not isinstance(entities_data, list):
                return []

            matching_entities = []

            attributes_data = self.storage.load(MemoryType.RELATIONSHIPS)

            if not isinstance(attributes_data, dict):
                return []

            for key, attr_data in attributes_data.items():
                if key.startswith("attr_"):
                    if (
                        isinstance(attr_data, dict)
                        and attr_data.get("attribute_name") == attribute_name
                        and attr_data.get("attribute_value") == attribute_value
                    ):
                        entity_id = attr_data.get("entity_id")

                        for entity_data in entities_data:
                            if (
                                isinstance(entity_data, dict)
                                and entity_data.get("id") == entity_id
                            ):
                                matching_entities.append(Entity.from_dict(entity_data))
                                break

            return matching_entities

        except Exception as e:
            logger.error(f"Error en get_entities_by_attribute: {e}")
            return []

    def export_memory(
        self,
        export_path: Union[str, Path],
    ) -> bool:
        """Exporta toda la memoria a un archivo JSON."""
        try:
            export_data = {}

            for memory_type in MemoryType:
                export_data[memory_type.value] = self.storage.load(memory_type)

            with open(export_path, "w", encoding="utf-8") as f:
                json.dump(
                    export_data,
                    f,
                    ensure_ascii=False,
                    indent=2,
                )

            logger.info(f"Operacion completada en export_memory")
            return True

        except Exception as e:
            logger.error(f"Error en export_memory: {e}")
            return False


_memory_manager = None


def get_memory_manager() -> MemoryManager:
    """Obtiene la instancia global del gestor de memoria."""
    global _memory_manager

    if _memory_manager is None:
        _memory_manager = MemoryManager()

    return _memory_manager


def save_entity(entity: Entity) -> bool:
    """Guarda una entidad."""
    return get_memory_manager().save_entity(entity)


def get_entity(entity_id: str) -> Optional[Entity]:
    """Obtiene una entidad."""
    return get_memory_manager().get_entity(entity_id)


def get_entities_by_type(entity_type: str) -> List[Entity]:
    """Obtiene entidades."""
    return get_memory_manager().get_entities_by_type(entity_type)


def find_entities(
    query: str = "",
    entity_type: Optional[str] = None,
) -> List[Entity]:
    """Busca entidades."""
    return get_memory_manager().find_entities(
        query,
        entity_type,
    )


def add_conversational_memory(
    message: str,
    response: str,
    **kwargs,
) -> bool:
    """Anade memoria conversacional."""
    return get_memory_manager().add_conversational_memory(
        message,
        response,
        **kwargs,
    )


def get_world_state() -> WorldState:
    """Obtiene el estado del mundo."""
    return get_memory_manager().get_world_state()


def update_world_state(key: str, value: Any) -> bool:
    """Actualiza el estado del mundo."""
    return get_memory_manager().update_world_state(
        key,
        value,
    )


def save_plan(plan: Plan) -> bool:
    """Guarda un plan."""
    return get_memory_manager().save_plan(plan)


def get_plan(plan_id: str) -> Optional[Plan]:
    """Obtiene un plan."""
    return get_memory_manager().get_plan(plan_id)


def update_learning_stats(
    action_name: str,
    success: bool,
    execution_time: float,
) -> bool:
    """Actualiza estadisticas de aprendizaje."""
    return get_memory_manager().update_learning_stats(
        action_name,
        success,
        execution_time,
    )


def resolve_entity_to_url(entity: Entity) -> Optional[str]:
    """Resuelve una entidad a una URL."""
    # Solo la URL guardada en la entidad y solo si es http(s) valida: no se
    # fabrica ninguna a partir del nombre (abriria una pagina no verificada).
    properties = getattr(entity, "properties", None)
    return valid_http_url(properties.get("url")) if isinstance(properties, dict) else None


def valid_http_url(value: Any) -> Optional[str]:
    """``value`` si es una URL http o https con dominio y sin espacios; si no, None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or any(character.isspace() for character in text):
        return None
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return text


def get_entity_attributes(entity: Entity) -> Dict[str, Any]:
    """Obtiene atributos extendidos de una entidad."""
    try:
        attributes = {
            "basic": {
                "id": entity.id,
                "name": entity.name,
                "type": entity.type,
                "confidence": entity.confidence,
                "aliases": entity.aliases,
                "tags": entity.tags,
            },
            "properties": entity.properties,
            "metadata": entity.metadata or {},
            "timestamps": {
                "created_at": entity.created_at,
                "updated_at": entity.updated_at,
            },
        }

        if entity.type == "streamer":
            attributes["calculated"] = {
                "platform_url": resolve_entity_to_url(entity),
                "category": entity.properties.get(
                    "category",
                    "unknown",
                ),
                "is_live": entity.properties.get(
                    "is_live",
                    False,
                ),
            }

        elif entity.type == "application":
            attributes["calculated"] = {
                "executable": entity.properties.get("executable"),
                "can_navigate": "url" in entity.properties,
                "has_ui_elements": len(entity.properties.get("ui_elements", {})) > 0,
            }

        elif entity.type == "platform":
            attributes["calculated"] = {
                "base_url": resolve_entity_to_url(entity),
                "supported_categories": entity.properties.get(
                    "categories",
                    [],
                ),
            }

        return attributes

    except Exception as e:
        logger.error(f"Error en get_entity_attributes: {e}")
        return {}


def create_goal_from_entity(
    entity: Entity,
    user_input: str,
) -> Optional[Dict[str, Any]]:
    """Integracion entidad -> Goal."""
    try:
        goal_type = None
        goal_description = ""

        if entity.type == "streamer":
            goal_type = "streamer_goal"
            goal_description = f"Navegar al streamer {entity.name}"

            if any(
                word in user_input.lower()
                for word in ["abrir", "ver", "watch", "ver stream"]
            ):
                return {
                    "type": goal_type,
                    "description": goal_description,
                    "target_entity": entity.id,
                    "target_url": resolve_entity_to_url(entity),
                    "required_capabilities": [
                        "navigate",
                        "new_tab",
                    ],
                    "priority": "high",
                }

        elif entity.type == "application":
            goal_type = "application_goal"
            goal_description = f"Abrir aplicaci\u00f3n {entity.name}"

            if "abrir" in user_input.lower() or "open" in user_input.lower():
                return {
                    "type": goal_type,
                    "description": goal_description,
                    "target_entity": entity.id,
                    "target_executable": entity.properties.get("executable"),
                    "required_capabilities": ["open_application"],
                    "priority": "medium",
                }

        elif entity.type == "platform":
            goal_type = "platform_goal"
            goal_description = f"Navegar a plataforma {entity.name}"

            if any(word in user_input.lower() for word in ["abrir", "ir", "go"]):
                return {
                    "type": goal_type,
                    "description": goal_description,
                    "target_entity": entity.id,
                    "target_url": resolve_entity_to_url(entity),
                    "required_capabilities": [
                        "navigate",
                        "new_tab",
                    ],
                    "priority": "medium",
                }

        return None

    except Exception as e:
        logger.error(f"Error en create_goal_from_entity: {e}")
        return None


def verify_entity_integrity(
    entity: Entity,
) -> Dict[str, Any]:
    """Verifica la integridad de una entidad."""
    try:
        verification_result = {
            "entity_id": entity.id,
            "is_valid": True,
            "issues": [],
            "warnings": [],
            "score": 100,
        }

        if not entity.id:
            verification_result["issues"].append("ID de entidad vac\u00edo")
            verification_result["is_valid"] = False
            verification_result["score"] -= 50

        if not entity.name:
            verification_result["issues"].append("Nombre de entidad vac\u00edo")
            verification_result["is_valid"] = False
            verification_result["score"] -= 30

        if not entity.type:
            verification_result["issues"].append("Tipo de entidad no especificado")
            verification_result["is_valid"] = False
            verification_result["score"] -= 20

        if entity.aliases:
            duplicate_aliases = []
            seen_aliases = set()

            for alias in entity.aliases:
                if alias.lower() in seen_aliases:
                    duplicate_aliases.append(alias)

                seen_aliases.add(alias.lower())

            if duplicate_aliases:
                verification_result["warnings"].append(
                    f"Aliases duplicados: {duplicate_aliases}"
                )
                verification_result["score"] -= 10

        if (
            entity.type in ["streamer", "application", "platform"]
            and "url" in entity.properties
        ):
            url = entity.properties["url"]

            if valid_http_url(url) is None:
                verification_result["warnings"].append(f"URL no parece v\u00e1lida: {url}")
                verification_result["score"] -= 15

        type_consistency_checks = {
            "streamer": ["url", "platform"],
            "application": ["executable"],
            "platform": ["url"],
        }

        if entity.type in type_consistency_checks:
            required_props = type_consistency_checks[entity.type]
            missing_props = []

            for prop in required_props:
                if prop not in entity.properties:
                    missing_props.append(prop)

            if missing_props:
                verification_result["warnings"].append(
                    f"Propiedades esperadas faltantes para "
                    f"tipo {entity.type}: {missing_props}"
                )
                verification_result["score"] -= 5

        return verification_result

    except Exception as e:
        logger.error(f"Error en verify_entity_integrity: {e}")

        return {
            "entity_id": entity.id,
            "is_valid": False,
            "issues": [f"Error de verificaci\u00f3n: {str(e)}"],
            "warnings": [],
            "score": 0,
        }
