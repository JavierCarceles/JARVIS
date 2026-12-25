"""
Descubrimiento de aplicaciones reutilizando primero las fuentes existentes del SO.

Unidad 3.8.5.1.4.7.2: localiza destinos de aplicaciones consultando, en orden,
(1) las fuentes de descubrimiento ya existentes (menu de aplicaciones/Get-StartApps,
accesos directos .lnk del menu Inicio, paquetes AppX, registro de desinstaladores,
rutas PATH y App Paths del registro de Windows) y (2), solo para destinos faltantes,
el inventario persistente del sistema de archivos como fuente complementaria.

Unidad 3.8.5.1.4.9.7: antes de consultar el inventario se verifica que este
pertenezca al equipo actual (`verificar_aislamiento_inventario`, delegado en
`SystemInventoryStorage.verificar_identidad_equipo`). Si la base de datos del
inventario se copio a otro equipo (host distinto), no se consultan ni se usan
los destinos del inventario y se senaliza que se exige reescaneo antes de
usarlos (`inventario_requiere_reescaneo`). `record_machine` nunca mezcla
identidades de equipos distintos en una misma base.

Este modulo NO lanza aplicaciones, no modifica `data/knowledge/entities.json` y sus
operaciones de descubrimiento son de lectura sola sobre el equipo. A partir de la
unidad 3.8.5.1.4.11, `auto_registrar_descubiertos` escribe en el catalogo global
`data/memory/entities.json` (upsert por ID estable, idempotente; sin tocar
`data/knowledge/entities.json`, sin lanzar aplicaciones y sin pedir alta manual).
Toda validacion de destino se delega en `ApplicationPreflight.validate_launch_destination`
(sin lanzar).
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

from src.core.log import get_logger
from src.core.operation_errors import redact_text
from src.hands.apps.aplicaciones_integradas_windows import VariantesBusqueda, variantes_para
from src.hands.apps.application_launch_classifier import (
    CONFIANZA_ALTA,
    CONFIANZA_BAJA,
    CONFIANZA_MEDIA,
    CONFIANZA_NINGUNA,
    LaunchClassification,
    LaunchClassifier,
    LaunchType,
    leer_version_archivo_windows,
    resolver_targets_accesos_directos,
)
from src.hands.apps.application_preflight import ApplicationPreflight
from src.hands.calibration.calibration_manager import CalibrationManager
from src.hands.inventory.system_inventory import (
    EntryType,
    es_ruta_almacen_componentes,
    generate_machine_id,
)
from src.hands.inventory.system_inventory_storage import (
    PREFIJO_SCAN_REGISTRO,
    SCAN_MODE_FULL,
    SCAN_RESULT_INTERRUPTED,
    SCAN_RESULT_OK,
    SystemInventoryStorage,
    texto_sin_acentos,
)
from src.memory.storage import Entity

logger = get_logger(__name__)


def _ahora_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Identificadores de fuente de descubrimiento (reutilizados, no se duplican)
# ---------------------------------------------------------------------------

FUENTE_START_MENU = "start_menu"
FUENTE_APPX = "appx"
FUENTE_UNINSTALL_REGISTRY = "uninstall_registry"
FUENTE_PATH = "path"
FUENTE_APP_PATHS = "app_paths"
FUENTE_INVENTARIO = "inventario"

# Fuentes de resolucion de mayor precedencia (no duplican mecanismos existentes;
# se reutilizan ApplicationManager y la deteccion de procesos del SO).
FUENTE_CATALOGO = "catalogo_conocido"          # ApplicationManager / conocimiento estructurado
FUENTE_APLICACION_ABIERTA = "aplicacion_abierta"  # proceso ya en ejecucion detectado en el SO

# Fuentes primarias (se consultan primero, en este orden de prioridad).
FUENTES_PRIMARIAS = (
    FUENTE_START_MENU,
    FUENTE_APPX,
    FUENTE_UNINSTALL_REGISTRY,
    FUENTE_PATH,
    FUENTE_APP_PATHS,
)

# Orden de precedencia de fuentes para resolucion por nombre (3.8.5.1.4.9.2).
# Menor numero = mayor precedencia. Una aplicacion ya abierta tiene la maxima
# precedencia, seguida del catalogo conocido, luego las fuentes nativas
# instaladas y, por ultimo, los candidatos del inventario.
_PRECEDENCIA_FUENTE = {
    FUENTE_APLICACION_ABIERTA: 0,
    FUENTE_CATALOGO: 1,
    FUENTE_START_MENU: 2,
    FUENTE_APPX: 3,
    FUENTE_UNINSTALL_REGISTRY: 4,
    FUENTE_PATH: 5,
    FUENTE_APP_PATHS: 6,
    FUENTE_INVENTARIO: 7,
}

# Fuentes cuya resolucion se considera autoritativa para un nombre: una
# aplicacion ya abierta en el SO o una entrada del catalogo conocido deciden
# de forma inequivoca y no generan ambiguedad por si solas (3.8.5.1.4.9.2).
_FUENTES_AUTORITATIVAS = {FUENTE_APLICACION_ABIERTA, FUENTE_CATALOGO}

# Indice de prioridad legado: menor numero = mayor prioridad al dedupar por destino.
# Se mantiene por compatibilidad; _PRECEDENCIA_FUENTE es la fuente de verdad.
_PRIORIDAD_FUENTE = {fuente: i for i, fuente in enumerate(FUENTES_PRIMARIAS)}
_PRIORIDAD_FUENTE[FUENTE_INVENTARIO] = len(FUENTES_PRIMARIAS)

# Extensiones tratadas como candidatos de lanzamiento al consultar el inventario.
_EXTENSIONS_CANDIDATOS = (".exe", ".lnk")

# Registro de candidatos desde file_entries (inventario SQLite ya escaneado).
FUENTE_INVENTARIO_SQLITE = "inventario_sqlite"
EVIDENCIA_ORIGEN_FILE_ENTRIES = "origen=file_entries_sqlite"
EVIDENCIA_NO_LANZABLE = "lanzable=false"
# Confianza numerica guardada en application_candidates.confidence.
_CONFIANZA_NUMERICA = {
    CONFIANZA_ALTA: 0.9,
    CONFIANZA_MEDIA: 0.7,
    CONFIANZA_BAJA: 0.4,
    CONFIANZA_NINGUNA: 0.1,
}
# Carpetas cuyos accesos directos son lanzadores de aplicaciones. "Recent" y
# similares se excluyen: apuntan a documentos personales.
_CARPETAS_LNK_ADMITIDAS = ("/start menu/programs/", "/desktop/")
_TAMANO_LOTE_UPSERT = 1000


def _ruta_comparable(ruta: Optional[str]) -> str:
    """Ruta con barras '/' y sin mayusculas, para comparar carpetas en
    cualquier SO (independiente de `normalize_path`, que depende del SO)."""
    return str(ruta or "").replace("\\", "/").casefold()


def _lnk_en_carpeta_admitida(ruta: Optional[str]) -> bool:
    """True si el acceso directo esta bajo el menu Inicio o un escritorio."""
    r = _ruta_comparable(ruta)
    return any(carpeta in r for carpeta in _CARPETAS_LNK_ADMITIDAS)


def _nombre_comparable(nombre: Optional[str]) -> str:
    """Nombre sin extension .exe/.lnk, sin mayusculas ni acentos."""
    texto = str(nombre or "").strip()
    base = texto.replace("\\", "/").rsplit("/", 1)[-1]
    raiz, extension = os.path.splitext(base)
    if extension.casefold() in _EXTENSIONS_CANDIDATOS:
        base = raiz
    # Misma normalizacion que la funcion SQL de busqueda por nombre.
    return texto_sin_acentos(base).strip()


def _candidate_id_inventario(machine_id: str, normalized_path: str) -> str:
    """Identificador estable de un candidato registrado desde file_entries."""
    base = f"{machine_id}|{normalized_path}".encode("utf-8")
    return "inv-" + hashlib.sha1(base).hexdigest()[:16]


def _carpetas_path_comparables() -> list[str]:
    """Carpetas de PATH en orden, comparables con `_ruta_comparable`."""
    carpetas: list[str] = []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        d = d.strip().strip('"')
        if d:
            carpetas.append(_ruta_comparable(d).rstrip("/"))
    return carpetas


def _aplicar_semantica_path(filas: list[dict]) -> list[dict]:
    """Entre filas con el mismo nombre de fichero, conserva solo la de la
    primera carpeta de PATH que lo contiene (como resuelve el SO un comando).
    Si ninguna de esas filas esta en PATH, las conserva todas (ambiguedad real).
    Mantiene el orden original."""
    grupos: dict[str, list[int]] = {}
    for i, fila in enumerate(filas):
        nombre = _ruta_comparable(fila.get("absolute_path")).rsplit("/", 1)[-1]
        grupos.setdefault(nombre or str(i), []).append(i)
    carpetas = _carpetas_path_comparables()
    descartados: set[int] = set()
    for indices in grupos.values():
        if len(indices) < 2:
            continue
        mejor_indice: Optional[int] = None
        mejor_posicion: Optional[int] = None
        for i in indices:
            carpeta = _ruta_comparable(filas[i].get("absolute_path")).rsplit("/", 1)[0]
            if carpeta in carpetas:
                posicion = carpetas.index(carpeta)
                if mejor_posicion is None or posicion < mejor_posicion:
                    mejor_posicion = posicion
                    mejor_indice = i
        if mejor_indice is not None:
            descartados.update(i for i in indices if i != mejor_indice)
    return [fila for i, fila in enumerate(filas) if i not in descartados]


@dataclass
class DiscoveredCandidate:
    """
    Candidato de aplicacion descubierto y clasificado.

    Combina la clasificacion de lanzamiento (`LaunchClassification`) con los
    metadatos de descubrimiento propios de esta unidad: de que fuente provino,
    si estuvo ya en el inventario y la decision del preflight (sin lanzar).
    """

    candidate_id: str
    name: str
    nombre_comercial: Optional[str] = None
    aliases: list[str] = field(default_factory=list)
    absolute_path: Optional[str] = None
    destination: Optional[str] = None
    volume: Optional[str] = None
    launch_type: Optional[str] = None
    launch_subtype: str = "desconocido"
    es_lanzable: bool = False
    evidencia: list[str] = field(default_factory=list)
    confianza: str = CONFIANZA_NINGUNA
    version: Optional[str] = None
    producto: Optional[str] = None
    fuente: str = FUENTE_INVENTARIO
    ultima_comprobacion: str = ""
    razon: str = ""
    requiere_preflight: bool = True
    advertencias: list[str] = field(default_factory=list)
    app_id: Optional[str] = None

    # Metadatos de descubrimiento (3.8.5.1.4.7.2).
    destino_original: Optional[str] = None
    fuentes_consultadas: list[str] = field(default_factory=list)
    esta_en_inventario: bool = False
    preflight_decision: Optional[dict] = None
    preflight_policy: Optional[dict] = None
    disponible: bool = True

    @classmethod
    def from_classification(
        cls,
        clasificacion: LaunchClassification,
        fuente: str,
        destino_original: Optional[str] = None,
        preflight_decision: Optional[dict] = None,
        preflight_policy: Optional[dict] = None,
        fuentes_consultadas: Optional[list[str]] = None,
        esta_en_inventario: bool = False,
    ) -> "DiscoveredCandidate":
        return cls(
            candidate_id=clasificacion.candidate_id,
            name=clasificacion.name,
            nombre_comercial=clasificacion.nombre_comercial,
            aliases=list(clasificacion.aliases),
            absolute_path=clasificacion.absolute_path,
            destination=clasificacion.destination,
            volume=clasificacion.volume,
            launch_type=clasificacion.launch_type,
            launch_subtype=clasificacion.launch_subtype.value,
            es_lanzable=clasificacion.es_lanzable,
            evidencia=list(clasificacion.evidencia),
            confianza=clasificacion.confianza,
            version=clasificacion.version,
            producto=clasificacion.producto,
            app_id=clasificacion.app_id,
            fuente=fuente,
            ultima_comprobacion=clasificacion.ultima_comprobacion,
            razon=clasificacion.razon,
            requiere_preflight=clasificacion.requiere_preflight,
            advertencias=list(clasificacion.advertencias),
            destino_original=destino_original,
            fuentes_consultadas=list(fuentes_consultadas or []),
            esta_en_inventario=esta_en_inventario,
            preflight_decision=dict(preflight_decision) if preflight_decision else None,
            preflight_policy=dict(preflight_policy) if preflight_policy else None,
        )

    def to_dict(self) -> dict:
        return {
            "candidate_id": self.candidate_id,
            "name": self.name,
            "nombre_comercial": self.nombre_comercial,
            "aliases": list(self.aliases),
            "absolute_path": self.absolute_path,
            "destination": self.destination,
            "volume": self.volume,
            "launch_type": self.launch_type,
            "launch_subtype": self.launch_subtype,
            "es_lanzable": self.es_lanzable,
            "evidencia": list(self.evidencia),
            "confianza": self.confianza,
            "version": self.version,
            "producto": self.producto,
            "fuente": self.fuente,
            "ultima_comprobacion": self.ultima_comprobacion,
            "razon": self.razon,
            "requiere_preflight": self.requiere_preflight,
            "advertencias": list(self.advertencias),
            "destino_original": self.destino_original,
            "fuentes_consultadas": list(self.fuentes_consultadas),
            "esta_en_inventario": self.esta_en_inventario,
            "preflight_decision": self.preflight_decision,
            "preflight_policy": self.preflight_policy,
            "disponible": self.disponible,
        }


@dataclass
class ResultadoResolucionCandidatos:
    """
    Resultado de la resolucion de candidatos por nombre con senal de ambiguedad
    (3.8.5.1.4.9.3).

    Cuando existen varias coincidencias plausibles para un mismo nombre y la
    evidencia no permite elegir una de forma inequivoca, ``ambiguo`` es True,
    ``requiere_desambiguacion`` es True y ``alternativas`` conserva todos los
    candidatos para que el llamador solicite desambiguacion al usuario en lugar
    de elegir silenciosamente uno posiblemente incorrecto. Ninguna aplicacion
    se lanza ni se modifica el catalogo conocido como consecuencia de este
    resultado.
    """

    candidatos: list[DiscoveredCandidate]
    ambiguo: bool
    motivo_ambiguedad: Optional[str]
    alternativas: list[DiscoveredCandidate]
    requiere_desambiguacion: bool
    fuente_autoritaria: Optional[str]

    def to_dict(self) -> dict:
        return {
            "candidatos": [c.to_dict() for c in self.candidatos],
            "ambiguo": self.ambiguo,
            "motivo_ambiguedad": self.motivo_ambiguedad,
            "alternativas": [c.to_dict() for c in self.alternativas],
            "requiere_desambiguacion": self.requiere_desambiguacion,
            "fuente_autoritaria": self.fuente_autoritaria,
        }


@dataclass
class CandidatoConCatalogo:
    """
    Resultado de vincular un `DiscoveredCandidate` con el catalogo global de
    aplicaciones (`ApplicationManager` / `data/memory/entities.json`) sin
    modificarlo.

    Mantiene separados los conceptos de la unidad 3.8.5.1.4.9.5: el archivo
    inventariado (origen del candidato), el propio candidato descubierto, la
    entidad global del catalogo (si existe) y su `ApplicationKnowledge`, y el
    destino autorizado (validado por `ApplicationPreflight`, sin lanzar). No
    lanza aplicaciones, no escribe en `entities.json` ni registra ni
    auto-registra candidatos (el puente de auto-registro corresponde a
    3.8.5.1.4.11) y no crea rutas paralelas de Brain/Planner/Executor.
    """

    candidato: DiscoveredCandidate
    en_catalogo_global: bool
    conocimiento: Optional[Any]
    fuente_autoritaria: Optional[str]

    def to_dict(self) -> dict:
        conocimiento = None
        if self.conocimiento is not None:
            conocimiento = {
                "name": self.conocimiento.name,
                "type": self.conocimiento.type,
                "executable": self.conocimiento.executable,
                "url": self.conocimiento.url,
                "login_required": self.conocimiento.login_required,
                "default_state": self.conocimiento.default_state.value,
                "capabilities": [
                    cap.capability.value for cap in (self.conocimiento.capabilities or [])
                ],
            }
        return {
            "candidato": self.candidato.to_dict(),
            "en_catalogo_global": self.en_catalogo_global,
            "conocimiento": conocimiento,
            "fuente_autoritaria": self.fuente_autoritaria,
        }


# ---------------------------------------------------------------------------
# Identidad global estable (unidad 3.8.5.1.4.11.2)
# ---------------------------------------------------------------------------

_TIPO_EVIDENCIA_PAQUETE = "paquete"
_TIPO_EVIDENCIA_FABRICANTE_PRODUCTO = "fabricante_producto"
_TIPO_EVIDENCIA_FABRICANTE_EJECUTABLE = "fabricante_ejecutable"
_TIPO_EVIDENCIA_NOMBRE_COMERCIAL = "nombre_comercial"
_TIPO_EVIDENCIA_INSUFICIENTE = "insuficiente"

_PREFIJO_ENTIDAD_PAQUETE = "paquete"
_PREFIJO_ENTIDAD_FABRICANTE_PRODUCTO = "fabprod"
_PREFIJO_ENTIDAD_FABRICANTE_EJECUTABLE = "fabexe"
_PREFIJO_ENTIDAD_NOMBRE = "nombre"
_PREFIJO_ENTIDAD_CANDIDATO = "candidato"


def _normalizar_texto_identidad(texto: Optional[str]) -> str:
    """Normaliza texto para usarlo como base de identidad estable.

    Aplica minusculas, recorta extremos, colapsa espacios interiores y elimina
    caracteres no alfanumericos. Nunca incluye rutas absolutas ni datos que
    puedan cambiar entre maquinas.
    """
    if not texto or not isinstance(texto, str):
        return ""
    normalizado = re.sub(r"\s+", " ", texto.strip()).lower()
    normalizado = re.sub(r"[^a-z0-9\s]", "", normalizado)
    return normalizado.strip()


@dataclass
class IdentidadGlobalEstable:
    """
    Identidad global estable de una aplicacion descubierta (3.8.5.1.4.11.2).

    La identidad se establece por evidencia estable disponible, en este orden
    de precedencia:

      1. identificador de paquete / AUMID (evidencia de aporte de fuente de
         descubrimiento, ej. catalogo de paquetes o registro de
         desinstaladores);
      2. fabricante + producto (metadatos de recursos de version del
         ejecutable, leidos del sistema operativo);
      3. nombre comercial normalizado (evidencia mas debil: por si sola no
         justifica fusionar entidades);
      4. insuficiente: no hay evidencia estable, el candidato se conserva
         separado con sus alternativas y no se fusiona por nombre.

    La ruta absoluta nunca es base de la identidad global: puede cambiar entre
    maquinas y no se usa para construir el ``entity_id``.
    """

    entity_id: str
    nombre_canonico: str
    tipo_evidencia: str
    evidencia_base: dict
    confianza: str
    fusionar_por_nombre_desaconsejado: bool
    alternativas: list


def _extraer_evidencia_identidad(candidato: DiscoveredCandidate) -> dict:
    """Extrae evidencia de identidad estable de un candidato descubierto.

    Lee metadatos verificables observados (identificador de paquete/AUMID
    cuando una fuente de descubrimiento lo aporta, fabricante y producto de los
    recursos de version del ejecutable, nombre comercial y version) sin
    basarse en la ruta absoluta como identidad.
    """
    evidencia: dict[str, Any] = {}
    nombre_comercial = str(candidato.nombre_comercial or "").strip()

    # Lectura real de recursos de version del ejecutable (CompanyName,
    # ProductName, versiones) cuando el destino existe en el equipo.
    ruta = str(candidato.absolute_path or "").strip()
    version_info: Optional[dict] = None
    if ruta and os.path.isfile(ruta):
        version_info = leer_version_archivo_windows(ruta)

    if version_info:
        if version_info.get("ProductName"):
            evidencia["nombre_comercial"] = version_info["ProductName"]
            nombre_comercial = str(version_info["ProductName"]).strip()
        if version_info.get("CompanyName"):
            evidencia["fabricante"] = str(version_info["CompanyName"]).strip()
        version = version_info.get("ProductVersion") or version_info.get("FileVersion")
        if version:
            evidencia["version"] = str(version).strip()
        evidencia["version_recurso_leida"] = True
    elif nombre_comercial:
        evidencia["nombre_comercial"] = nombre_comercial

    # Datos ya observados por el clasificador.
    if (
        candidato.producto
        and str(candidato.producto).strip()
        and str(candidato.producto).strip().lower() != nombre_comercial.lower()
    ):
        evidencia.setdefault("fabricante", str(candidato.producto).strip())
    if candidato.producto and str(candidato.producto).strip():
        evidencia.setdefault("producto", str(candidato.producto).strip())
    if candidato.version:
        evidencia.setdefault("version", str(candidato.version).strip())

    # Identificador de paquete / AUMID aportado por alguna fuente de descubrimiento.
    for item in candidato.evidencia:
        if isinstance(item, str) and item.startswith("paquete_id:"):
            evidencia["paquete_id"] = item[len("paquete_id:"):].strip()
            break
    # AUMID de Get-StartApps ("Familia!App"): no depende del idioma ni de la ruta.
    app_id = str(getattr(candidato, "app_id", None) or "").strip()
    if "paquete_id" not in evidencia and "!" in app_id:
        evidencia["paquete_id"] = app_id

    # Nombre del fichero ejecutable: distingue aplicaciones del mismo
    # fabricante y producto (todos los .exe de Windows comparten el producto
    # "Microsoft Windows Operating System"; Word y Excel, "Microsoft Office") y,
    # a diferencia del producto, no esta traducido.
    if ruta:
        import ntpath

        fichero = ntpath.basename(ruta.replace("/", "\\")).strip().casefold()
        if fichero.endswith(".exe"):
            evidencia["ejecutable"] = fichero

    evidencia["fuentes"] = list(
        dict.fromkeys([str(candidato.fuente or "")] + list(candidato.fuentes_consultadas or []))
    )
    return evidencia


def calcular_identidad_estable(candidato: DiscoveredCandidate) -> IdentidadGlobalEstable:
    """
    Calcula la identidad global estable de un candidato (3.8.5.1.4.11.2).

    Precedencia de evidencia estable:
      1. paquete_id / AUMID (maxima estabilidad, independiente de la ruta);
      2. fabricante + nombre del ejecutable (independiente de la ruta y del
         idioma del sistema);
      3. fabricante + producto, solo si no hay ejecutable;
      4. nombre comercial normalizado (evidencia mas debil: no fusiona entidades
         por nombre solo; se mantienen separadas con alternativas);
      5. insuficiente: sin evidencia estable, el candidato se conserva separado.

    Nunca se usa la ruta absoluta como base de la identidad global.
    """
    evidencia = _extraer_evidencia_identidad(candidato)
    nombre_canonico = _normalizar_texto_identidad(
        candidato.nombre_comercial or candidato.name or ""
    )
    confianza = str(candidato.confianza or CONFIANZA_NINGUNA)
    nombre_normalizado = _normalizar_texto_identidad(candidato.name or "")

    # 1. Identificador de paquete / AUMID: maxima estabilidad.
    paquete_id = str(evidencia.get("paquete_id", "")).strip()
    if paquete_id:
        return IdentidadGlobalEstable(
            entity_id=f"{_PREFIJO_ENTIDAD_PAQUETE}:{paquete_id}",
            nombre_canonico=nombre_canonico or nombre_normalizado,
            tipo_evidencia=_TIPO_EVIDENCIA_PAQUETE,
            evidencia_base=evidencia,
            confianza=confianza,
            fusionar_por_nombre_desaconsejado=False,
            alternativas=[],
        )

    # 2. Fabricante + ejecutable: estable, independiente de la ruta de
    #    instalacion y del idioma del sistema. El producto no sirve como
    #    identidad: lo comparten aplicaciones distintas y en los programas de
    #    Windows esta traducido ("Sistema operativo Microsoft Windows").
    fabricante = str(evidencia.get("fabricante", "")).strip()
    producto = str(evidencia.get("producto", "")).strip()
    ejecutable = str(evidencia.get("ejecutable", "")).strip()
    if fabricante and ejecutable:
        return IdentidadGlobalEstable(
            entity_id=(
                f"{_PREFIJO_ENTIDAD_FABRICANTE_EJECUTABLE}:"
                f"{_normalizar_texto_identidad(fabricante)}:"
                f"{ejecutable}"
            ),
            nombre_canonico=nombre_canonico or nombre_normalizado,
            tipo_evidencia=_TIPO_EVIDENCIA_FABRICANTE_EJECUTABLE,
            evidencia_base=evidencia,
            confianza=confianza,
            fusionar_por_nombre_desaconsejado=False,
            alternativas=[],
        )

    # 3. Fabricante + producto (sin ejecutable conocido).
    if fabricante and producto:
        return IdentidadGlobalEstable(
            entity_id=(
                f"{_PREFIJO_ENTIDAD_FABRICANTE_PRODUCTO}:"
                f"{_normalizar_texto_identidad(fabricante)}:"
                f"{_normalizar_texto_identidad(producto)}"
            ),
            nombre_canonico=nombre_canonico or nombre_normalizado,
            tipo_evidencia=_TIPO_EVIDENCIA_FABRICANTE_PRODUCTO,
            evidencia_base=evidencia,
            confianza=confianza,
            fusionar_por_nombre_desaconsejado=False,
            alternativas=[],
        )

    # 4. Nombre comercial normalizado: evidencia mas debil, no fusiona por nombre solo.
    if nombre_canonico:
        return IdentidadGlobalEstable(
            entity_id=f"{_PREFIJO_ENTIDAD_NOMBRE}:{nombre_canonico}",
            nombre_canonico=nombre_canonico,
            tipo_evidencia=_TIPO_EVIDENCIA_NOMBRE_COMERCIAL,
            evidencia_base=evidencia,
            confianza=confianza,
            fusionar_por_nombre_desaconsejado=True,
            alternativas=[candidato.to_dict()],
        )

    # 5. Evidencia insuficiente: se conserva el candidato separado con alternativas.
    clave_sufijo = candidato.candidate_id or nombre_normalizado or "desconocido"
    return IdentidadGlobalEstable(
        entity_id=f"{_PREFIJO_ENTIDAD_CANDIDATO}:{clave_sufijo}",
        nombre_canonico=nombre_canonico or nombre_normalizado,
        tipo_evidencia=_TIPO_EVIDENCIA_INSUFICIENTE,
        evidencia_base=evidencia,
        confianza=confianza,
        fusionar_por_nombre_desaconsejado=True,
        alternativas=[candidato.to_dict()],
    )


# ---------------------------------------------------------------------------
# Registro minimo de aplicacion del catalogo global (unidad 3.8.5.1.4.11.3)
# ---------------------------------------------------------------------------

# Claves de propiedades del registro minimo que debe incluir cada entidad de
# tipo "application" del catalogo global `data/memory/entities.json`.
PROP_RUTA_ABSOLUTA_OBSERVADA = "ruta_absoluta_observada"
PROP_TIPO_LANZAMIENTO_NATIVO = "tipo_lanzamiento_nativo"
PROP_ESTADO_DISPONIBLE = "estado_disponible"
VALOR_ESTADO_DISPONIBLE = "available"
VALOR_ESTADO_NO_DISPONIBLE = "no_disponible"
PROP_FECHA_OBSERVACION = "fecha_observacion"
PROP_FUENTE_OBSERVACION = "fuente_observacion"
PROP_EVIDENCIA_OBSERVACION = "evidencia_observacion"
PROP_CAPACIDADES_VERIFICADAS = "capacidades_verificadas"
PROP_CAPACIDADES_NO_VERIFICADAS = "capacidades_no_verificadas"
PROP_TIPO_EVIDENCIA_IDENTIDAD = "tipo_evidencia_identidad"
PROP_FUSION_POR_NOMBRE_DESACONSEJADA = "fusionar_por_nombre_desaconsejada"

# Campos obligatorios del registro minimo. Sin ellos el registro no es valido
# para persistir en el catalogo global de aplicaciones.
_CAMPOS_REQUERIDOS_REGISTRO_MINIMO = (
    "entity_id",
    "nombre",
    "tipo",
    "aliases",
    "categoria_rol",
    "estado_disponible",
    "fecha_observacion",
    "fuente_observacion",
    "evidencia_observacion",
)


def destino_observable(candidato: DiscoveredCandidate) -> bool:
    """
    Indica si el destino del candidato fue observado como accesible.

    Se considera observable cuando existe un archivo de disco en la ruta
    absoluta observada (ejecutable, acceso directo, etc.) o, para destinos
    que no son archivos de disco (paquetes, URI, lanzadores), cuando se
    conserva un destino nativo verificado. Un paquete sin ruta ni destino es
    observable si una fuente aporto su AUMID (``app_id`` o evidencia
    ``paquete_id:``) con forma ``Familia!App``. Nunca se asume disponibilidad
    solo por la extension de archivo.
    """
    if str(candidato.absolute_path or "").strip() and os.path.isfile(
        str(candidato.absolute_path)
    ):
        return True
    if not str(candidato.absolute_path or "").strip() and str(
        candidato.destination or ""
    ).strip():
        return True
    # Aplicacion empaquetada sin ruta ni destino (Get-StartApps / menu Inicio):
    # su destino nativo es el AUMID ("Familia!App") que reporto el propio SO.
    tipo = getattr(candidato.launch_type, "value", candidato.launch_type)
    if str(tipo or "") == "paquete" and _aumid_observado(candidato):
        return True
    return False


def _aumid_observado(candidato: DiscoveredCandidate) -> str:
    """AUMID aportado por una fuente de descubrimiento (nunca inferido del nombre)."""
    for item in list(candidato.evidencia or []):
        if isinstance(item, str) and item.startswith("paquete_id:"):
            valor = item[len("paquete_id:"):].strip()
            if "!" in valor:
                return valor
    app_id = str(getattr(candidato, "app_id", None) or "").strip()
    return app_id if "!" in app_id else ""


@dataclass
class RegistroMinimoAplicacion:
    """
    Registro minimo de aplicacion del catalogo global
    `data/memory/entities.json` (3.8.5.1.4.11.3).

    Cada entidad creada o actualizada del catalogo global incluye como minimo:
    identificador estable, nombre, aliases observados y seguros, categoria/rol
    clasificado, ruta absoluta observada cuando existe, tipo de lanzamiento
    nativo y estado `available` con fecha, fuente de observacion y evidencia.

    Los paquetes y URI sin `.exe` conservan su identificador y su destino
    nativo verificado (la ruta absoluta queda ausente). Nunca se inventan
    capacidades: `capacidades_verificadas` y `capacidades_no_verificadas`
    permanecen vacias a menos que existan acciones reales que las sustenten.
    El identificador estable proviene de `calcular_identidad_estable`
    (3.8.5.1.4.11.2) y nunca incorpora rutas absolutas.
    """

    entity_id: str
    nombre: str
    tipo: str = "application"
    aliases: list[str] = field(default_factory=list)
    categoria_rol: str = "desconocido"
    ruta_absoluta_observada: Optional[str] = None
    tipo_lanzamiento_nativo: Optional[str] = None
    estado_disponible: str = VALOR_ESTADO_DISPONIBLE
    fecha_observacion: str = ""
    fuente_observacion: str = ""
    evidencia_observacion: list[str] = field(default_factory=list)
    capacidades_verificadas: list[str] = field(default_factory=list)
    capacidades_no_verificadas: list[str] = field(default_factory=list)
    metadata: Optional[dict] = None
    created_at: str = ""
    updated_at: str = ""

    def a_dict_entidad(self) -> dict:
        """
        Convierte el registro en un diccionario compatible con `Entity` de
        `src.memory.storage`, listo para persistir en `entities.json`.

        Ese catalogo viaja por git a otros equipos: no lleva la ruta de este
        (sigue en la SQLite local) ni la carpeta del usuario en la evidencia.
        """
        properties: dict[str, Any] = {
            PROP_RUTA_ABSOLUTA_OBSERVADA: None,
            PROP_TIPO_LANZAMIENTO_NATIVO: self.tipo_lanzamiento_nativo,
            PROP_ESTADO_DISPONIBLE: self.estado_disponible,
            PROP_FECHA_OBSERVACION: self.fecha_observacion,
            PROP_FUENTE_OBSERVACION: self.fuente_observacion,
            PROP_EVIDENCIA_OBSERVACION: [redact_text(str(dato)) for dato in self.evidencia_observacion],
            PROP_CAPACIDADES_VERIFICADAS: list(self.capacidades_verificadas),
            PROP_CAPACIDADES_NO_VERIFICADAS: list(self.capacidades_no_verificadas),
        }
        if self.metadata:
            properties.update(self.metadata)
        return {
            "id": self.entity_id,
            "type": self.tipo,
            "name": self.nombre,
            "properties": properties,
            "aliases": list(self.aliases),
            "tags": [self.categoria_rol] if self.categoria_rol else [],
            "confidence": 1.0,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def construir_registro_minimo_aplicacion(
    candidato: DiscoveredCandidate,
    identidad: IdentidadGlobalEstable,
    ahora_iso: Optional[str] = None,
) -> RegistroMinimoAplicacion:
    """
    Construye el registro minimo de aplicacion de un candidato descubierto
    y su identidad global estable (3.8.5.1.4.11.3).

    Reutiliza `calcular_identidad_estable` (3.8.5.1.4.11.2) para el
    `entity_id` estable, nunca la ruta absoluta. Clasifica el rol a partir
    del `launch_subtype` real del candidato. Marca `estado_disponible` como
    `available` solo cuando el destino fue observado como accesible
    (archivo existente o destino nativo de paquete/URI/lanzador); conserva
    la ruta absoluta observada cuando existe y nunca inventa capacidades.
    """
    ahora = ahora_iso or _ahora_iso()
    observable = destino_observable(candidato)
    ruta = str(candidato.absolute_path or "").strip() or None
    launch_subtype = getattr(candidato.launch_subtype, "value", None)
    categoria_rol = (
        str(launch_subtype) if launch_subtype else str(candidato.launch_subtype or "desconocido")
    )
    return RegistroMinimoAplicacion(
        entity_id=identidad.entity_id,
        nombre=str(
            identidad.nombre_canonico
            or candidato.nombre_comercial
            or candidato.name
            or ""
        ),
        tipo="application",
        aliases=list(candidato.aliases or []),
        categoria_rol=categoria_rol,
        ruta_absoluta_observada=ruta,
        tipo_lanzamiento_nativo=candidato.launch_type,
        estado_disponible=(
            VALOR_ESTADO_DISPONIBLE if observable else VALOR_ESTADO_NO_DISPONIBLE
        ),
        fecha_observacion=ahora,
        fuente_observacion=str(candidato.fuente or ""),
        evidencia_observacion=list(candidato.evidencia or []),
        capacidades_verificadas=[],
        capacidades_no_verificadas=[],
        metadata={
            PROP_TIPO_EVIDENCIA_IDENTIDAD: identidad.tipo_evidencia,
            PROP_FUSION_POR_NOMBRE_DESACONSEJADA: bool(
                identidad.fusionar_por_nombre_desaconsejado
            ),
        },
        created_at=ahora,
        updated_at=ahora,
    )


def _datos_para_validar_registro(
    registro: Union[RegistroMinimoAplicacion, dict],
) -> dict:
    """
    Normaliza un registro minimo (dataclass o diccionario, tambien en forma
    de diccionario `Entity` de `a_dict_entidad`) a los nombres de campo del
    registro minimo para validar sus campos obligatorios.
    """
    if isinstance(registro, RegistroMinimoAplicacion):
        return {
            "entity_id": registro.entity_id,
            "nombre": registro.nombre,
            "tipo": registro.tipo,
            "aliases": list(registro.aliases or []),
            "categoria_rol": registro.categoria_rol,
            "estado_disponible": registro.estado_disponible,
            "fecha_observacion": registro.fecha_observacion,
            "fuente_observacion": registro.fuente_observacion,
            "evidencia_observacion": list(registro.evidencia_observacion or []),
        }
    datos = dict(registro)
    # Soporte para diccionario estilo Entity (claves id/name/type/tags/properties).
    if "id" in datos and "entity_id" not in datos:
        datos["entity_id"] = datos.get("id")
    if "name" in datos and "nombre" not in datos:
        datos["nombre"] = datos.get("name")
    if "type" in datos and "tipo" not in datos:
        datos["tipo"] = datos.get("type")
    propiedades = datos.get("properties") or {}
    if isinstance(propiedades, dict):
        for campo in (
            "estado_disponible",
            "fecha_observacion",
            "fuente_observacion",
            "evidencia_observacion",
        ):
            if campo not in datos and campo in propiedades:
                datos[campo] = propiedades[campo]
    if "categoria_rol" not in datos and datos.get("tags"):
        tags = datos["tags"]
        datos["categoria_rol"] = tags[0] if tags else ""
    return datos


def validar_registro_minimo_aplicacion(
    registro: Union[RegistroMinimoAplicacion, dict],
) -> list[str]:
    """
    Devuelve los campos obligatorios faltantes de un registro minimo de
    aplicacion. Lista vacia cuando el registro es valido para persistir en
    el catalogo global de aplicaciones.
    """
    datos = _datos_para_validar_registro(registro)
    faltantes: list[str] = []
    for campo in _CAMPOS_REQUERIDOS_REGISTRO_MINIMO:
        valor = datos.get(campo)
        if valor is None or (isinstance(valor, str) and valor.strip() == ""):
            faltantes.append(campo)
    return faltantes


# ---------------------------------------------------------------------------
# Fusion de upsert preservando campos definidos manualmente (unidad 3.8.5.1.4.11.5)
# ---------------------------------------------------------------------------

# Campos de nivel superior que el pipeline de auto-registro posee y refresca
# en cada upsert. `created_at` se preserva siempre (momento de creacion original).
_CAMPOS_SUPERIOR_REFRESCAR = {"updated_at"}

# Claves de `properties` que el pipeline gestiona (datos de observacion).
# Cualquier otra clave de properties de la entidad existente se considera
# definida manualmente y se preserva ante un upsert repetido.
_PROPIEDADES_OBSERVACION = {
    PROP_RUTA_ABSOLUTA_OBSERVADA,
    PROP_TIPO_LANZAMIENTO_NATIVO,
    PROP_ESTADO_DISPONIBLE,
    PROP_FECHA_OBSERVACION,
    PROP_FUENTE_OBSERVACION,
    PROP_EVIDENCIA_OBSERVACION,
    PROP_CAPACIDADES_VERIFICADAS,
    PROP_CAPACIDADES_NO_VERIFICADAS,
    PROP_TIPO_EVIDENCIA_IDENTIDAD,
    PROP_FUSION_POR_NOMBRE_DESACONSEJADA,
}


def _fusionar_entidad_existente(existing: dict, nuevo: dict) -> dict:
    """
    Fusiona un registro nuevo de auto-registro sobre una entidad existente
    del catalogo global (`data/memory/entities.json`), preservando los campos
    que el usuario u otro componente definieron manualmente (3.8.5.1.4.11.5).

    Se parte de la entidad existente (se conserva `created_at`, `nombre`,
    `aliases`, `tags`, `confidence` y cualquier propiedad adicional) y solo
    se refrescan `updated_at` y las propiedades de observacion propias del
    pipeline. Asi un upsert repetido nunca borra datos definidos manualmente.
    El upsert actua por ID estable, por lo que nunca duplica ni elimina
    entidades no-aplicacion.
    """
    resultado = dict(existing)
    resultado["updated_at"] = nuevo.get(
        "updated_at", resultado.get("updated_at")
    )

    props_exist = existing.get("properties") or {}
    props_nuevo = nuevo.get("properties") or {}
    resultado_props = dict(props_exist)
    for clave in _PROPIEDADES_OBSERVACION:
        if clave in props_nuevo:
            resultado_props[clave] = props_nuevo[clave]
    resultado["properties"] = resultado_props
    return resultado


# ---------------------------------------------------------------------------
# Orquestador de descubrimiento
# ---------------------------------------------------------------------------

class ApplicationDiscovery:
    """
    Descubre aplicaciones reutilizando primero las fuentes existentes del SO.

    El inventario persistente solo se consulta como fuente complementaria para
    localizar destinos que no aparecieron en las fuentes primarias. Nada se
    lanza, nada se modifica en el catalogo conocido y nada se infiere como
    capacidad confirmada.
    """

    def __init__(
        self,
        preflight: Optional[ApplicationPreflight] = None,
        clasificador: Optional[LaunchClassifier] = None,
        storage: Optional[SystemInventoryStorage] = None,
        calibration: Optional[CalibrationManager] = None,
        machine_id: Optional[str] = None,
        app_manager: Optional[Any] = None,
    ) -> None:
        self.preflight = preflight or ApplicationPreflight()
        # El clasificador ya valida con preflight internamente (.7.10).
        self.clasificador = clasificador or LaunchClassifier(preflight=self.preflight)
        self.storage = storage or SystemInventoryStorage()
        self.calibration = calibration or CalibrationManager()
        self.machine_id = machine_id or generate_machine_id()
        # Gestor del catalogo global (ApplicationManager / entities.json).
        # Inyectable para pruebas; por defecto la instancia singleton real.
        from src.hands.apps.applications_core import get_application_manager

        self.app_manager = app_manager or get_application_manager()
        # Estado de la ultima resolucion: candidatos cuyo destino dejo de ser
        # accesible (ruta cambiada, desaparecida o inaccesible); su estado se
        # actualiza (disponible=False) y su ruta no se intenta ni se devuelve.
        self._inaccesibles_ultima_resolucion: list[DiscoveredCandidate] = []
        # Informe de aislamiento del equipo para el inventario persistente
        # (unidad 3.8.5.1.4.9.7): se rellena al verificar la identidad antes de
        # usar destinos del inventario.
        self._informe_aislamiento_ultima_resolucion: Optional[dict] = None

    # ------------------------------------------------------------------ #
    # API publica
    # ------------------------------------------------------------------ #

    def descubrir_todos(
        self,
        limite_por_fuente: int = 50,
        incluir_inventario: bool = True,
    ) -> list[DiscoveredCandidate]:
        """
        Devuelve candidatos de aplicaciones descubiertos.

        Orden de consulta: primero las fuentes primarias existentes del SO
        (menu de aplicaciones, paquetes, registro, accesos directos, PATH,
        App Paths) y, solo para destinos faltantes, el inventario persistente.

        Parametros:
        - limite_por_fuente: tope de candidatos leidos de cada fuente
          (evita lecturas ilimitadas del equipo).
        - incluir_inventario: si True, complementa con el inventario los
          destinos no cubiertos por las fuentes primarias.

        No lanza aplicaciones, no modifica entities.json ni el catalogo conocido.
        """
        fuentes_consultadas: list[str] = []

        # 1) Fuentes primarias existentes (reutilizadas, no se duplican).
        primarios = self._fuentes_primarias(limite_por_fuente)
        for fuente in FUENTES_PRIMARIAS:
            if any(str(p.get("source", "")).casefold() == fuente for p in primarios):
                fuentes_consultadas.append(fuente)

        # Dedup por destino real antes de clasificar (evita trabajo duplicado y
        # conserva la fuente de mayor prioridad para cada destino).
        primarios_unicos = self._dedup_por_destino(primarios)

        descubiertos = self._clasificar_y_validar(
            primarios_unicos, fuentes_consultadas=list(fuentes_consultadas)
        )

        # 2) Complemento de inventario solo para destinos faltantes.
        if incluir_inventario:
            nombres_cubiertos = {
                str(c.name or "").casefold() for c in descubiertos if c.name
            }
            destinos_cubiertos = {
                str(c.destination or "").casefold() for c in descubiertos if c.destination
            }
            complemento = self._complemento_inventario(
                nombres_cubiertos,
                destinos_cubiertos,
                limite_por_fuente,
                fuentes_consultadas=list(fuentes_consultadas),
            )
            descubiertos.extend(complemento)

        descubiertos.sort(
            key=lambda c: (
                {"alta": 3, "media": 2, "baja": 1, "ninguna": 0}.get(c.confianza, 0),
                len(c.evidencia),
            ),
            reverse=True,
        )
        return descubiertos

    def buscar_por_nombre(
        self,
        nombre: str,
        incluir_inventario: bool = True,
        limite_por_fuente: int = 50,
    ) -> list[DiscoveredCandidate]:
        """
        Busca candidatos por nombre aplicando el orden de precedencia de
        fuentes (3.8.5.1.4.9.2):

        1. Aplicacion ya abierta (proceso en ejecucion detectado en el SO).
        2. Catalogo conocido (ApplicationManager / conocimiento estructurado).
        3. Fuentes nativas instaladas (menu, paquetes, registro, PATH, App Paths).
        4. Candidatos del inventario persistente (fuente complementaria).

        Se conserva la procedencia (`fuente`) y la confianza (`confianza`) de
        cada candidato, y se deduplica por destino real conservando la fuente
        de mayor precedencia. No lanza aplicaciones ni modifica el catalogo.
        """
        if not nombre or not isinstance(nombre, str):
            return []
        nombre = nombre.strip()
        if not nombre:
            return []

        nombre_lower = nombre.casefold()
        fuentes_consultadas: list[str] = []
        crudos: list[dict[str, Any]] = []

        # ------------------------------------------------------------------
        # Paso 1: catalogo conocido (ApplicationManager) - alta precedencia.
        # ------------------------------------------------------------------
        catalogo = self._candidato_desde_catalogo(nombre)
        if catalogo is not None:
            fuentes_consultadas.append(catalogo["source"])
            crudos.append(catalogo)

        # ------------------------------------------------------------------
        # Paso 2: fuentes nativas instaladas (FUENTES_PRIMARIAS).
        # ------------------------------------------------------------------
        variantes = variantes_para(nombre)
        primarios = self._fuentes_primarias(
            limite_por_fuente, nombre_filtro=nombre_lower, variantes=variantes
        )
        for fuente in FUENTES_PRIMARIAS:
            if any(str(p.get("source", "")).casefold() == fuente for p in primarios):
                fuentes_consultadas.append(fuente)

        def _coincide_busqueda(p: dict[str, Any]) -> bool:
            nombre_p = str(p.get("name", ""))
            if nombre_lower in nombre_p.casefold():
                return True
            if variantes is None:
                return False
            return (
                variantes.coincide_nombre(nombre_p)
                or variantes.coincide_app_id(p.get("app_id"))
                or variantes.coincide_ejecutable(nombre_p)
            )

        coincidencias = [p for p in primarios if _coincide_busqueda(p)]
        for c in coincidencias:
            crudos.append(
                {
                    **c,
                    "source": str(c.get("source", "")).strip(),
                    "fuentes_consultadas": list(fuentes_consultadas),
                }
            )

        # ------------------------------------------------------------------
        # Paso 2b: busqueda directa por ruta de produccion en PATH.
        # _fuentes_primarias limita el total de candidatos recolectados (100
        # en total entre start_menu y PATH) y puede descartar un ejecutable
        # valido (p. ej. notepad.exe en system32) si el limite se agota con
        # entradas de directorios anteriores. Asimismo, una entidad de
        # catalogo con alias ambiguo (p. ej. "notepad" como alias del SO)
        # puede poblar crudos sin destino ejecutable. Cuando ninguno de los
        # candidatos tiene una ruta de destino valida, buscar directamente el
        # ejecutable por nombre en cada carpeta de PATH garantiza que la ruta
        # de produccion sea localizable sin recorrido recursivo del disco.
        # ------------------------------------------------------------------
        def _destino_texto(c: Any) -> str:
            return str(c.get("destination") or c.get("absolute_path") or "").strip()

        tiene_destino_valido = any(_destino_texto(c) for c in crudos)
        if not tiene_destino_valido:
            try:
                raw_path = os.environ.get("PATH", "")
                visto_destinos = {
                    _destino_texto(c).casefold()
                    for c in crudos
                    if c.get("destination") or c.get("absolute_path")
                }
                for directory in [d for d in raw_path.split(os.pathsep) if d]:
                    if not os.path.isdir(directory):
                        continue
                    nombres_exe = [nombre + ".exe", nombre] + sorted(
                        variantes.ejecutables if variantes is not None else []
                    )
                    for candidato_nombre in nombres_exe:
                        ruta = os.path.join(directory, candidato_nombre)
                        if os.path.isfile(ruta):
                            ruta_norm = os.path.normcase(os.path.abspath(ruta))
                            if ruta_norm in visto_destinos:
                                continue
                            crudos.append(
                                {
                                    "candidate_id": ruta,
                                    "name": candidato_nombre,
                                    "absolute_path": ruta,
                                    "destination": ruta,
                                    "source": FUENTE_PATH,
                                    "volume": None,
                                    "fuentes_consultadas": list(fuentes_consultadas),
                                }
                            )
                            visto_destinos.add(ruta_norm)
                            break
                    if any(_destino_texto(c) for c in crudos):
                        break
            except (OSError, PermissionError):
                pass

        # ------------------------------------------------------------------
        # Paso 3: inventario persistente como fuente complementaria solo si
        # el nombre no quedo resuelto por catalogo ni fuentes nativas.
        # ------------------------------------------------------------------
        nombres_resueltos = {
            str(c.get("name", "")).casefold() for c in crudos if c.get("name")
        }
        destinos_resueltos = {
            str(c.get("destination") or c.get("absolute_path", "")).casefold()
            for c in crudos
            if c.get("destination") or c.get("absolute_path")
        }
        if incluir_inventario and (
            not crudos or nombre_lower not in nombres_resueltos
        ):
            self.verificar_aislamiento_inventario()
            if not self.inventario_utilizable_para_maquina_actual:
                # 3.8.5.1.4.9.7: el inventario pertenece a otro equipo (base de
                # datos copiada a otro host); no se consultan ni se usan sus
                # destinos hasta reescanear el equipo actual.
                entradas = []
            else:
                try:
                    self.storage.connect()
                    # El filtro por nombre va en la consulta SQL: si se
                    # filtrara despues, el LIMIT devolveria las primeras .exe
                    # de todo el inventario (millones de entradas) y casi
                    # nunca la aplicacion buscada.
                    entradas = self.storage.search(
                        machine_id=self.machine_id,
                        extension=".exe",
                        tipo=EntryType.FILE.value,
                        disponible=True,
                        limit=limite_por_fuente,
                        solo_volumes_montados=True,
                        name_contains=nombre,
                    )
                except (OSError, PermissionError, sqlite3.Error):
                    entradas = []
                except Exception:
                    entradas = []
                finally:
                    try:
                        self.storage.close()
                    except Exception:
                        pass

            if entradas:
                fuentes_consultadas.append(FUENTE_INVENTARIO)
                # Filtrar por nombre en Python (coincidencia case-insensitive de
                # subcadena), consistente con _complemento_inventario que no usa
                # el filtro exacto de name en storage.search.
                entradas_filtradas = [
                    e
                    for e in entradas
                    if nombre_lower in str(e.get("name", "")).casefold()
                    and not es_ruta_almacen_componentes(str(e.get("absolute_path", "")))
                    and str(e.get("name", "")).casefold() not in nombres_resueltos
                    and str(e.get("absolute_path", "")).casefold()
                    not in destinos_resueltos
                ]
                for e in entradas_filtradas:
                    crudos.append(
                        {
                            "candidate_id": str(e.get("absolute_path", "")),
                            "name": str(e.get("name", "")),
                            "absolute_path": str(e.get("absolute_path", "")),
                            "destination": str(e.get("absolute_path", "")),
                            "source": FUENTE_INVENTARIO,
                            "volume": str(e.get("volume", "")) or None,
                            "last_checked_at": str(e.get("last_checked_at", "")),
                            "fuentes_consultadas": list(fuentes_consultadas),
                            "esta_en_inventario": True,
                        }
                    )

        if not crudos:
            return []

        # ------------------------------------------------------------------
        # Marcar como "aplicacion ya abierta" los candidatos cuyo proceso
        # este en ejecucion: elevan su fuente a la maxima precedencia.
        # ------------------------------------------------------------------
        crudos = self._elevar_si_abierta(crudos)

        # ------------------------------------------------------------------
        # Deduplicar por destino real conservando la fuente de mayor
        # precedencia.
        # ------------------------------------------------------------------
        unicos = self._dedup_por_destino(crudos)

        # ------------------------------------------------------------------
        # 3.8.5.1.4.9.4: antes de clasificar/validar, descartar los candidatos
        # cuyo destino ya no es accesible en el equipo (ruta cambiada,
        # desaparecida o inaccesible), actualizando su estado. Asi no se
        # intenta la ruta obsoleta y la resolucion se repite con las fuentes
        # vigentes.
        # ------------------------------------------------------------------
        ahora = _ahora_iso()
        unicos_vigentes: list[dict[str, Any]] = []
        inaccesibles: list[DiscoveredCandidate] = []
        for c in unicos:
            destino = c.get("absolute_path") or c.get("destination")
            if self._destino_compruebe_en_disco(destino) and not self._existe_destino_vigente(
                c, destino
            ):
                inaccesibles.append(self._candidato_inaccesible(c, destino, ahora))
                continue
            unicos_vigentes.append(c)
        self._inaccesibles_ultima_resolucion = inaccesibles

        return self._clasificar_y_validar(
            unicos_vigentes,
            fuente_defecto=FUENTE_INVENTARIO,
            fuentes_consultadas=fuentes_consultadas,
        )

    def buscar_por_nombre_con_desambiguacion(
        self,
        nombre: str,
        incluir_inventario: bool = True,
        limite_por_fuente: int = 50,
    ) -> ResultadoResolucionCandidatos:
        """
        Resuelve un nombre por fuentes conservando todas las alternativas y
        senalando ambiguedad cuando la evidencia no permite elegir una
        (3.8.5.1.4.9.3).

        `buscar_por_nombre` ya devuelve todos los candidatos encontrados sin
        elegir uno silenciosamente. Este metodo anade la senal explicita de
        ambiguedad: cuando existen varias coincidencias plausibles para el
        mismo nombre y ninguna fuente autoritativa (aplicacion ya abierta o
        catalogo conocido) resuelve de forma inequivoca, ``ambiguo`` es True,
        ``requiere_desambiguacion`` es True y ``alternativas`` contiene todos
        los candidatos para que el llamador solicite desambiguacion al usuario.

        No lanza aplicaciones, no modifica el catalogo conocido ni persiste
        capacidades inferidas.
        """
        candidatos = self.buscar_por_nombre(
            nombre,
            incluir_inventario=incluir_inventario,
            limite_por_fuente=limite_por_fuente,
        )
        ambiguo, motivo, fuente_autoritaria = self._evaluar_ambiguedad(candidatos)
        return ResultadoResolucionCandidatos(
            candidatos=list(candidatos),
            ambiguo=ambiguo,
            motivo_ambiguedad=motivo,
            alternativas=list(candidatos) if ambiguo else [],
            requiere_desambiguacion=ambiguo,
            fuente_autoritaria=fuente_autoritaria,
        )

    # ------------------------------------------------------------------ #
    # Conexion con el catalogo global (ApplicationManager / ApplicationKnowledge)
    # (unidad 3.8.5.1.4.9.5)
    # ------------------------------------------------------------------ #

    def _conocimiento_para_candidato(
        self, candidato: DiscoveredCandidate
    ) -> Optional[Any]:
        """
        Resuelve el candidato contra el catalogo global probando, en orden:
        (1) el nombre del candidato tal cual; (2) el nombre del ejecutable sin
        extension (ej. "notepad.exe" -> "notepad"); (3) el nombre comercial
        observado. Solo usa `ApplicationManager.get_application` (contrato
        verificado); nunca escribe ni registra en el catalogo.
        """
        nombres_a_probar: list[str] = []
        nombre = str(candidato.nombre_comercial or candidato.name or "").strip()
        if nombre:
            nombres_a_probar.append(nombre)
        ruta = str(candidato.absolute_path or candidato.destination or "").strip()
        if ruta:
            try:
                stem = Path(ruta).stem
            except (OSError, ValueError):
                stem = ""
            if stem and stem.casefold() != nombre.casefold():
                nombres_a_probar.append(stem)
        for nombre_probar in dict.fromkeys(nombres_a_probar):
            app = self.app_manager.get_application(nombre_probar)
            if app is not None:
                return app
        return None

    def vincular_con_catalogo(
        self, candidatos: list[DiscoveredCandidate]
    ) -> list[CandidatoConCatalogo]:
        """
        Vincula cada candidato resuelto con el catalogo global de aplicaciones
        (`ApplicationManager` / `data/memory/entities.json`) mediante contratos
        verificados: `get_application_manager()` y
        `ApplicationManager.get_application(nombre)`.

        Cuando un candidato se encuentra en el catalogo se devuelve su
        `ApplicationKnowledge` con `en_catalogo_global=True`; si no, se devuelve
        `en_catalogo_global=False` y `conocimiento=None`. La fuente autoritativa
        se preserva cuando el candidato ya proviene de una fuente autoritativa
        (aplicacion ya abierta o catalogo conocido).

        No lanza aplicaciones, no modifica `entities.json`, no registra ni
        auto-registra candidatos (el puente de auto-registro corresponde a
        3.8.5.1.4.11) y no crea rutas paralelas de Brain/Planner/Executor.
        """
        vinculados: list[CandidatoConCatalogo] = []
        for c in candidatos:
            conocimiento = self._conocimiento_para_candidato(c)
            en_catalogo = conocimiento is not None
            fuente_prop = str(c.fuente or "").strip()
            if fuente_prop in _FUENTES_AUTORITATIVAS:
                fuente_autoritaria = fuente_prop
            elif en_catalogo:
                fuente_autoritaria = FUENTE_CATALOGO
            else:
                fuente_autoritaria = None
            vinculados.append(
                CandidatoConCatalogo(
                    candidato=c,
                    en_catalogo_global=en_catalogo,
                    conocimiento=conocimiento,
                    fuente_autoritaria=fuente_autoritaria,
                )
            )
        return vinculados

    # ------------------------------------------------------------------ #
    # Conexion de descubrimiento con requisitos de calibracion (3.8.6.1.2)
    # ------------------------------------------------------------------ #

    def registrar_requisitos_de_calibracion_descubiertos(
        self,
        incluir_inventario: bool = True,
        limite_por_fuente: int = 50,
        calibrador=None,
    ) -> List[Dict[str, Any]]:
        """
        Descubre aplicaciones, vincula cada una al catalogo global y, para
        aquellas con requisito de calibracion de la fase 3.5
        (ApplicationKnowledge.calibration_policy), registra un
        CalibrationElement en el calibrador mejorado para que el planificador
        los vea a traves de get_calibration_requirements_for_goal.

        El requisito se separa del resultado: ya_calibrada se consulta a
        CalibrationManager.is_application_calibrated. No lanza aplicaciones,
        no modifica entities.json y no crea rutas paralelas de ejecucion.

        Devuelve, por aplicacion descubierta, el requisito separado del
        resultado de calibracion (ver CalibrationManager.get_aplicaciones_con_requisito_de_calibracion).
        """
        candidatos = self.descubrir_todos(
            incluir_inventario=incluir_inventario, limite_por_fuente=limite_por_fuente
        )
        vinculados = self.vincular_con_catalogo(candidatos)
        if calibrador is None:
            try:
                from src.hands.calibration.calibrator import get_enhanced_calibrator

                calibrador = get_enhanced_calibrator()
            except Exception:
                calibrador = None
        if calibrador is not None:
            for vinculado in vinculados:
                conocimiento = vinculado.conocimiento
                if conocimiento is None:
                    continue
                elementos = list(
                    getattr(conocimiento, "calibration_policy", None) or []
                )
                if not elementos:
                    continue
                app_name = str(getattr(conocimiento, "name", "") or "")
                if not app_name:
                    continue
                ya_calibrada = bool(
                    self.calibration.is_application_calibrated(
                        {"name": app_name, "app_id": ""}
                    )
                )
                for elemento in elementos:
                    elemento = str(elemento).strip()
                    if not elemento:
                        continue
                    # element_type lleva el nombre del elemento para coincidir
                    # con el mapeo de objetivos del planificador
                    # (get_calibration_requirements_for_goal).
                    element_id = f"{app_name}.{elemento}"
                    try:
                        from src.hands.calibration.calibrator import (
                            CalibrationElement,
                            CalibrationStatus,
                        )

                        status = (
                            CalibrationStatus.CALIBRATED
                            if ya_calibrada
                            else CalibrationStatus.NOT_CALIBRATED
                        )
                        calibrador.elements[element_id] = CalibrationElement(
                            id=element_id,
                            name=elemento,
                            application=app_name,
                            element_type=elemento,
                            calibration_status=status,
                        )
                    except Exception:
                        continue
        aplicaciones_dict = [
            {
                "name": str(getattr(c, "name", "") or "").strip(),
                "app_id": "",
                "source": str(getattr(c, "fuente", "") or "").strip(),
            }
            for c in candidatos
            if str(getattr(c, "name", "") or "").strip()
        ]
        return self.calibration.get_aplicaciones_con_requisito_de_calibracion(
            aplicaciones_dict, app_manager=self.app_manager
        )

    def buscar_por_nombre_con_catalogo(
        self,
        nombre: str,
        incluir_inventario: bool = True,
        limite_por_fuente: int = 50,
    ) -> tuple[list[DiscoveredCandidate], list[CandidatoConCatalogo]]:
        """
        Resuelve un nombre por fuentes (como `buscar_por_nombre`) y vincula cada
        candidato resuelto con el catalogo global de aplicaciones.

        Retorna `(candidatos, vinculados)` con el mismo orden: `candidatos` es
        la lista de `DiscoveredCandidate` y `vinculado[i]` es la vinculacion de
        `candidatos[i]` con `ApplicationManager`/`ApplicationKnowledge`. No
        lanza aplicaciones ni modifica `entities.json`.
        """
        candidatos = self.buscar_por_nombre(
            nombre,
            incluir_inventario=incluir_inventario,
            limite_por_fuente=limite_por_fuente,
        )
        vinculados = self.vincular_con_catalogo(candidatos)
        return candidatos, vinculados

    def _evaluar_ambiguedad(
        self, candidatos: list[DiscoveredCandidate]
    ) -> tuple[bool, Optional[str], Optional[str]]:
        """
        Evalua si una lista de candidatos resuelta para un mismo nombre es
        ambigua (3.8.5.1.4.9.3).

        Reglas:
        - 0 o 1 candidato: no hay ambiguedad (no hay nada que elegir).
        - Si exactamente una fuente autoritativa (aplicacion abierta o
          catalogo conocido) resuelve el nombre, esa fuente decide: no es
          ambigua.
        - Si varias fuentes autoritativas resuelven a destinos distintos: la
          ambiguedad es real aunque sean fuentes autoritativas.
        - Sin fuente autoritativa y varios candidatos con destinos distintos:
          la evidencia no permite elegir uno de forma inequivoca; se conservan
          las alternativas y se requiere desambiguacion.

        Retorna (es_ambiguo, motivo_ambiguedad, fuente_autoritaria).
        """
        if not candidatos:
            return False, None, None
        if len(candidatos) == 1:
            fuente = str(candidatos[0].fuente or "").strip()
            return (
                False,
                None,
                fuente if fuente in _FUENTES_AUTORITATIVAS else None,
            )
        autoritativas = [
            c
            for c in candidatos
            if str(c.fuente or "").strip() in _FUENTES_AUTORITATIVAS
        ]
        if len(autoritativas) == 1:
            return False, None, str(autoritativas[0].fuente or "").strip()
        if len(autoritativas) > 1:
            return (
                True,
                "Varias fuentes autoritativas resuelven el mismo nombre a "
                "destinos distintos; se conservan alternativas y se requiere "
                "desambiguaci\u00f3n",
                None,
            )
        return (
            True,
            f"Se encontraron {len(candidatos)} candidatos plausibles para el "
            "nombre sin evidencia que permita elegir uno de forma inequ\u00edvoca; "
            "se conservan alternativas y se requiere desambiguaci\u00f3n",
            None,
        )

    def _candidato_desde_catalogo(
        self, nombre: str
    ) -> Optional[dict[str, Any]]:
        """
        Resuelve el nombre contra ApplicationManager (catalogo conocido).

        Devuelve un dict de candidato crudo con fuente
        ``catalogo_conocido``, o ``None`` si no existe en el catalogo. Si el
        proceso ya esta en ejecucion, eleva la fuente a
        ``aplicacion_abierta``. No lanza nada ni modifica el catalogo.
        """
        from src.hands.apps.applications_core import (
            _is_process_running,
            get_application_manager,
        )

        app_manager = get_application_manager()
        app = app_manager.get_application(nombre)
        if app is None:
            return None

        fuente = FUENTE_CATALOGO
        ejecutable = str(getattr(app, "executable", None) or "").strip()
        # Resolver nombres bare (ej. "notepad.exe") a su ruta absoluta real
        # mediante PATH/App Paths, igual que _check_application_available, para
        # que preflight pueda validar el destino existente.
        ruta_absoluta: Optional[str] = None
        if ejecutable:
            if os.path.isabs(ejecutable) or any(
                sep in ejecutable for sep in ("/", "\\")
            ):
                ruta_absoluta = ejecutable if os.path.isfile(ejecutable) else None
            else:
                resuelto = shutil.which(ejecutable)
                ruta_absoluta = resuelto if resuelto else None
        if ejecutable and ruta_absoluta and _is_process_running(
            os.path.basename(ruta_absoluta)
        ):
            fuente = FUENTE_APLICACION_ABIERTA

        return {
            "candidate_id": ruta_absoluta or ejecutable or nombre,
            "name": app.name,
            "absolute_path": ruta_absoluta,
            "destination": ruta_absoluta or getattr(app, "url", None) or None,
            "source": fuente,
            "volume": self._volumen_de(ruta_absoluta) if ruta_absoluta else None,
            "last_checked_at": "",
            "fuentes_consultadas": [fuente],
        }

    def _elevar_si_abierta(
        self, candidatos: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """
        Eleva a ``aplicacion_abierta`` la fuente de los candidatos cuyo proceso
        ya este en ejecucion en el sistema operativo.

        La deteccion usa ``_is_process_running`` sobre el ejecutable del
        candidato (lectura sola del SO, no lanza nada). Cuando se eleva, la
        fuente pasa a la maxima precedencia del orden de 3.8.5.1.4.9.2.
        """
        from src.hands.apps.applications_core import _is_process_running

        resultado: list[dict[str, Any]] = []
        for c in candidatos:
            fuente = str(c.get("source", "")).strip()
            ruta = c.get("absolute_path") or c.get("destination")
            nombre = str(c.get("name", "")).strip()
            es_abierta = False
            if ruta and os.path.isfile(ruta):
                exe = os.path.basename(ruta)
                if _is_process_running(exe):
                    es_abierta = True
            elif nombre:
                if _is_process_running(nombre):
                    es_abierta = True
            if es_abierta:
                c = dict(c)
                c["source"] = FUENTE_APLICACION_ABIERTA
                consultadas = list(
                    dict.fromkeys(
                        c.get("fuentes_consultadas", [])
                        + [FUENTE_APLICACION_ABIERTA]
                    )
                )
                c["fuentes_consultadas"] = consultadas
            resultado.append(c)
        return resultado

    def candidatos_lanzables(
        self,
        limite_por_fuente: int = 50,
        incluir_inventario: bool = True,
    ) -> list[DiscoveredCandidate]:
        """
        Devuelve solo los candidatos clasificados como lanzables
        (`es_lanzable == True`), tras validar el destino con preflight
        (sin lanzar nada).
        """
        return [
            c
            for c in self.descubrir_todos(
                limite_por_fuente=limite_por_fuente,
                incluir_inventario=incluir_inventario,
            )
            if c.es_lanzable
        ]

    @property
    def candidatos_inaccesibles_ultima_resolucion(self) -> list[DiscoveredCandidate]:
        """Candidatos de la ultima resolucion cuyo destino ya no es accesible
        en el equipo (ruta cambiada, desaparecida o inaccesible).

        Su estado fue actualizado (``disponible=False``, ``ultima_comprobacion``
        y evidencia de inaccesibilidad) y su ruta no se intento ni se devolvio
        como resultado de la resolucion; la resolucion se repite con las fuentes
        vigentes (3.8.5.1.4.9.4).
        """
        return list(self._inaccesibles_ultima_resolucion)

    # ------------------------------------------------------------------ #
    # Aislamiento por equipo y volumen del inventario (3.8.5.1.4.9.7)
    # ------------------------------------------------------------------ #

    def verificar_aislamiento_inventario(self) -> dict:
        """Comprueba si el inventario persistente pertenece al equipo actual.

        Delegacion en `SystemInventoryStorage.verificar_identidad_equipo`.
        Detecta el caso de base de datos copiada a otro equipo (host distinto)
        y exige reescaneo/revalidacion antes de usar cualquier destino del
        inventario: cuando el equipo no coincide, el inventario no se consulta
        ni se usan sus destinos.

        Retorna un diccionario con `maquina_actual`, `maquina_registrada`,
        `equipo_coincide`, `bloqueado`, `requiere_reescaneo`,
        `inventario_utilizable` y `motivo`. El resultado se almacena en
        `informe_aislamiento_ultima_resolucion`.
        """
        informe = self.storage.verificar_identidad_equipo(self.machine_id)
        if not isinstance(informe, dict):
            # Almacenamiento sin informe de identidad de equipo (doble de
            # prueba o implementacion sin esta capacidad): no se puede exigir
            # el aislamiento, por lo que no se bloquea el inventario.
            normalizado: dict[str, object] = {
                "maquina_actual": self.machine_id,
                "maquina_registrada": None,
                "equipo_coincide": True,
                "bloqueado": False,
                "requiere_reescaneo": False,
                "motivo": None,
                "inventario_utilizable": True,
            }
        else:
            normalizado: dict[str, object] = {
                "maquina_actual": informe.get("maquina_actual"),
                "maquina_registrada": informe.get("maquina_registrada"),
                "equipo_coincide": bool(informe.get("equipo_coincide", False)),
                "bloqueado": bool(informe.get("bloqueado", False)),
                "requiere_reescaneo": bool(informe.get("requiere_reescaneo", False)),
                "motivo": informe.get("motivo"),
                "inventario_utilizable": bool(
                    informe.get("equipo_coincide", False)
                    and not informe.get("bloqueado", False)
                ),
            }
        self._informe_aislamiento_ultima_resolucion = dict(normalizado)
        return normalizado

    @property
    def informe_aislamiento_ultima_resolucion(self) -> dict:
        """Informe de aislamiento del equipo de la ultima verificacion del
        inventario (ver `verificar_aislamiento_inventario`)."""
        return dict(self._informe_aislamiento_ultima_resolucion or {})

    @property
    def inventario_requiere_reescaneo(self) -> bool:
        """True si el inventario pertenece a otro equipo y hay que reescanear
        antes de usar sus destinos."""
        informe = self._informe_aislamiento_ultima_resolucion or {}
        return bool(informe.get("requiere_reescaneo", False))

    @property
    def inventario_utilizable_para_maquina_actual(self) -> bool:
        """True si el inventario persistente puede consultarse para el equipo
        actual (equipo coincidente y sin bloqueo)."""
        informe = self._informe_aislamiento_ultima_resolucion or {}
        return bool(informe.get("inventario_utilizable", False))

    def registrar_candidatos(
        self,
        candidatos: list[DiscoveredCandidate],
        volume: str,
        scan_id: Optional[str] = None,
    ) -> int:
        """Persiste una lista de candidatos clasificados en `application_candidates`.

        Registra de forma duradera, por cada candidato: fuente, ruta/destino,
        tipo de lanzamiento, version/producto si existe, ultima comprobacion,
        evidencia y nivel de confianza (unidad 3.8.5.1.4.7.6).

        Gestiona el ciclo de vida del escaneo (begin_scan_run / end_scan_run)
        para que la insercion sea atomica y el bloqueo de concurrencia se
        libere al finalizar.

        Parametros:
        - candidatos: lista de `DiscoveredCandidate` a registrar.
        - volume: volumen de destino para el escaneo de registro.
        - scan_id: identificador de escaneo opcional; si no se proporciona,
          se genera uno nuevo.

        Retorna:
        Numero de candidatos insertados.
        """
        if not candidatos:
            return 0
        self.storage.connect()
        self.storage.record_machine(self.machine_id)
        scan = scan_id or f"{PREFIJO_SCAN_REGISTRO}{uuid.uuid4()}"
        ahora = _ahora_iso()
        try:
            self.storage.begin_scan_run(
                scan_id=scan,
                machine_id=self.machine_id,
                volume=volume,
                mode=SCAN_MODE_FULL,
                started_at=ahora,
            )
            filas = [
                {
                    "candidate_id": c.candidate_id,
                    "name": c.name,
                    "absolute_path": c.absolute_path,
                    "launch_type": c.launch_type,
                    "confidence": c.confianza,
                    "version": c.version,
                    "producto": c.producto,
                    "evidencia": c.evidencia,
                    "source": c.fuente,
                    "last_checked_at": c.ultima_comprobacion,
                }
                for c in candidatos
            ]
            insertados = self.storage.insert_application_candidates(
                scan_id=scan,
                machine_id=self.machine_id,
                volume=volume,
                candidates=filas,
            )
            self.storage.end_scan_run(
                scan_id=scan,
                finished_at=ahora,
                result=SCAN_RESULT_OK,
                entries_count=insertados,
            )
            return insertados
        except Exception:
            try:
                self.storage.end_scan_run(
                    scan_id=scan,
                    finished_at=_ahora_iso(),
                    result=SCAN_RESULT_INTERRUPTED,
                    entries_count=0,
                )
            except Exception:
                pass
            raise

    # ------------------------------------------------------------------ #
    # Auto-registro de candidatos descubiertos en el catalogo global
    # (unidad 3.8.5.1.4.11.4)
    # ------------------------------------------------------------------ #

    def auto_registrar_descubiertos(
        self,
        limite_por_fuente: int = 50,
        incluir_inventario: bool = True,
        memory_manager: Optional[Any] = None,
    ) -> dict[str, Any]:
        """
        Auto-registra cada candidato descubierto (incluidos los `.exe`
        accesibles de RecorridoVolumen/inventario y las fuentes nativas de
        Windows `.lnk`, AppX, registro de desinstaladores, PATH y App Paths)
        en el catalogo global `data/memory/entities.json`, sin intervencion
        manual y sin filtrar por ser GUI: registra CLI, servicios,
        instaladores, actualizadores, controladores y roles desconocidos,
        etiquetando cada rol correctamente.

        Para cada candidato accesible calcula la identidad estable
        (3.8.5.1.4.11.2), construye el registro minimo de aplicacion
        (3.8.5.1.4.11.3), valida sus campos obligatorios y lo guarda mediante
        `MemoryManager.save_entity` (upsert por ID estable, idempotente; rechaza
        JSON corrupto sin vaciar el catalogo). No lanza aplicaciones ni pide
        alta manual al usuario.

        Parametros:
        - limite_por_fuente: tope de candidatos leidos de cada fuente.
        - incluir_inventario: si True, complementa con el inventario los
          destinos no cubiertos por las fuentes primarias.
        - memory_manager: gestor de memoria destino; por defecto el del
          `ApplicationManager` asociado (`data/memory/entities.json`).

        Retorna:
        Resumen con contadores y detalle de registrados, omitidos y errores.
        """
        mm = memory_manager or self.app_manager.memory_manager
        descubiertos = self.descubrir_todos(
            limite_por_fuente=limite_por_fuente,
            incluir_inventario=incluir_inventario,
        )
        registrados: list[dict[str, Any]] = []
        omitidos: list[dict[str, Any]] = []
        errores: list[dict[str, Any]] = []
        for c in descubiertos:
            # .11.4: no filtrar por GUI; solo exigir que el destino sea
            # accesible/observable en el equipo.
            if not destino_observable(c):
                omitidos.append(
                    {
                        "candidato": c.name,
                        "razon": "destino_no_observable",
                        "fuente": c.fuente,
                    }
                )
                continue
            identidad = calcular_identidad_estable(c)
            registro = construir_registro_minimo_aplicacion(c, identidad)
            faltantes = validar_registro_minimo_aplicacion(registro)
            if faltantes:
                omitidos.append(
                    {
                        "candidato": c.name,
                        "razon": "campos_obligatorios_faltantes",
                        "faltantes": faltantes,
                        "fuente": c.fuente,
                    }
                )
                continue
            try:
                entidad_nueva = Entity.from_dict(registro.a_dict_entidad())
                entidad_para_guardar = entidad_nueva
                # .11.5: si la entidad ya existe en el catalogo, fusionar
                # preservando los campos definidos manualmente y refrescando
                # solo los datos de observacion propios del pipeline.
                existente = mm.get_entity(entidad_nueva.id)
                if existente is not None:
                    fusionada = _fusionar_entidad_existente(
                        existente.to_dict(), entidad_nueva.to_dict()
                    )
                    entidad_para_guardar = Entity.from_dict(fusionada)
                ok = mm.save_entity(entidad_para_guardar)
            except Exception as exc:  # noqa: BLE001
                errores.append(
                    {
                        "candidato": c.name,
                        "razon": f"excepcion:{type(exc).__name__}",
                        "fuente": c.fuente,
                    }
                )
                continue
            if ok:
                registrados.append(registro.a_dict_entidad())
            else:
                errores.append(
                    {
                        "candidato": c.name,
                        "razon": "guardado_rechazado_por_gestor",
                        "fuente": c.fuente,
                    }
                )
        return {
            "total_descubiertos": len(descubiertos),
            "registrados": len(registrados),
            "omitidos": len(omitidos),
            "errores": len(errores),
            "detalle_registrados": registrados,
            "detalle_omitidos": omitidos,
            "detalle_errores": errores,
        }

    # ------------------------------------------------------------------ #
    # Auto-registro de candidatos ya persistidos en el inventario local
    # hacia el catalogo global con preservacion entre equipos
    # (unidad 3.8.5.1.4.11.9)
    # ------------------------------------------------------------------ #

    def auto_registrar_candidatos_inventario(
        self,
        candidatos: list[DiscoveredCandidate],
    ) -> dict[str, Any]:
        """
        Upserta candidatos ya persistidos en el inventario SQLite local hacia
        el catalogo global `data/memory/entities.json`, con garantias de
        preservacion entre equipos (3.8.5.1.4.11.9):

        - Maquina-scopado: verifica que el inventario pertenezca al equipo
          actual (`verificar_aislamiento_inventario`). Si el inventario esta
          bloqueado (base de otro equipo) o no esta poblado para el
          `machine_id` actual, queda BLOQUEADA/NO VERIFICADA y no se registra
          nada ni se escanean volumenes.
        - Solo agrega/actualiza entidades (upsert por ID estable); nunca
          elimina entidades globales de otros equipos ni entidades no-app.
        - Nunca marca como desaparecidas aplicaciones no incluidas en la
          muestra procesada (importacion parcial/interrumpida es solo
          aditiva: solo agrega/actualiza observaciones comprobadas).
        - La ausencia local de una aplicacion no elimina su entidad global:
          solo se actualiza el inventario del `machine_id` cuando existe
          evidencia local valida.

        Parametros:
        - candidatos: lista de `DiscoveredCandidate` ya leidos del inventario
          SQLite (filtrados por `machine_id` actual).

        Retorna:
        Resumen con contadores de registrados, omitidos, errores, bloqueados
        y detalle de cada uno.
        """
        # Verificar aislamiento del inventario por equipo.
        informe = self.verificar_aislamiento_inventario()
        bloqueado = bool(informe.get("bloqueado"))
        equipo_coincide = bool(informe.get("equipo_coincide"))

        if bloqueado or not equipo_coincide:
            # BLOQUEADA/NO VERIFICADA: inventario de otro equipo o no poblado
            # para el equipo actual. No se registra nada.
            return {
                "registrados": 0,
                "omitidos": 0,
                "errores": 0,
                "bloqueados": len(candidatos),
                "bloqueado": bloqueado,
                "no_verificado": not bloqueado and not equipo_coincide,
                "motivo": (
                    informe.get("motivo")
                    or "Inventario no disponible para el equipo actual."
                ),
                "detalle_registrados": [],
                "detalle_omitidos": [],
                "detalle_errores": [],
                "detalle_bloqueados": [
                    {"candidato": c.name, "razon": "inventario_no_disponible_para_maquina", "fuente": c.fuente}
                    for c in candidatos
                ],
            }

        mm = self.app_manager.memory_manager
        registrados: list[dict[str, Any]] = []
        omitidos: list[dict[str, Any]] = []
        errores: list[dict[str, Any]] = []

        for c in candidatos:
            # Solo registrar candidatos con destino observable (evidencia real).
            if not destino_observable(c):
                omitidos.append(
                    {
                        "candidato": c.name,
                        "razon": "destino_no_observable",
                        "fuente": c.fuente,
                    }
                )
                continue
            identidad = calcular_identidad_estable(c)
            registro = construir_registro_minimo_aplicacion(c, identidad)
            faltantes = validar_registro_minimo_aplicacion(registro)
            if faltantes:
                omitidos.append(
                    {
                        "candidato": c.name,
                        "razon": "campos_obligatorios_faltantes",
                        "faltantes": faltantes,
                        "fuente": c.fuente,
                    }
                )
                continue
            try:
                entidad_nueva = Entity.from_dict(registro.a_dict_entidad())
                # Upsert por ID estable: preserva campos definidos manualmente
                # y entidades no-app preexistentes (3.8.5.1.4.11.5).
                existente = mm.get_entity(entidad_nueva.id)
                if existente is not None:
                    fusionada = _fusionar_entidad_existente(
                        existente.to_dict(), entidad_nueva.to_dict()
                    )
                    entidad_para_guardar = Entity.from_dict(fusionada)
                else:
                    entidad_para_guardar = entidad_nueva
                ok = mm.save_entity(entidad_para_guardar)
            except Exception as exc:  # noqa: BLE001
                errores.append(
                    {
                        "candidato": c.name,
                        "razon": f"excepcion:{type(exc).__name__}",
                        "fuente": c.fuente,
                    }
                )
                continue
            if ok:
                registrados.append(registro.a_dict_entidad())
            else:
                errores.append(
                    {
                        "candidato": c.name,
                        "razon": "guardado_rechazado_por_gestor",
                        "fuente": c.fuente,
                    }
                )

        return {
            "registrados": len(registrados),
            "omitidos": len(omitidos),
            "errores": len(errores),
            "bloqueados": 0,
            "bloqueado": False,
            "no_verificado": False,
            "motivo": None,
            "detalle_registrados": registrados,
            "detalle_omitidos": omitidos,
            "detalle_errores": errores,
            "detalle_bloqueados": [],
        }

    # ------------------------------------------------------------------ #
    # Registro de candidatos desde el inventario ya escaneado (file_entries)
    # ------------------------------------------------------------------ #

    def registrar_candidatos_desde_inventario(
        self,
        volumenes: Optional[list[str]] = None,
        incluir_winsxs: bool = False,
        resolver_lnk: Optional[Callable[[list[str]], dict[str, Optional[str]]]] = None,
        progreso: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        """
        Convierte las entradas `.exe` y `.lnk` de `file_entries` del ultimo
        escaneo completo (resultado `ok`) de cada volumen en filas de
        `application_candidates` del `machine_id` actual, sin reescanear.

        - `volumenes`: volumenes a procesar; por defecto los montados
          (`storage.obtener_volumes_montados`).
        - `.exe` fuera del almacen de componentes WinSxS (salvo
          `incluir_winsxs=True`); `.lnk` solo bajo "Start Menu/Programs" o
          "Desktop" (nunca "Recent": son documentos personales).
        - Los `.lnk` se resuelven por lotes (`resolver_lnk`, por defecto
          `resolver_targets_accesos_directos`) y se clasifican con
          `LaunchClassifier(lnk_targets=...)`. No se filtra por GUI: CLI,
          servicios e instaladores se registran con su clasificacion.
        - Se descartan las filas cuyo fichero ya no existe (sin tipo de
          lanzamiento).
        - Upsert idempotente por `candidate_id` estable
          ("inv-" + sha1(machine_id|normalized_path)[:16]) en lotes de 1000.
        - No escribe en `entities.json`: el auto-registro en el catalogo
          global sigue siendo bajo demanda al resolver por nombre.

        Devuelve un informe con el detalle por volumen (`scan_id`, `leidos`,
        `omitidos_winsxs`, `registrados`, `lanzables`, `por_tipo`,
        `por_subtipo`, `segundos`, ...) y los totales.
        """
        return self._registrar_desde_inventario(
            self.storage,
            volumenes=volumenes,
            incluir_winsxs=incluir_winsxs,
            resolver_lnk=resolver_lnk,
            progreso=progreso,
        )

    def _registrar_desde_inventario(
        self,
        storage: SystemInventoryStorage,
        volumenes: Optional[list[str]] = None,
        incluir_winsxs: bool = False,
        resolver_lnk: Optional[Callable[[list[str]], dict[str, Optional[str]]]] = None,
        progreso: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        """Implementacion de `registrar_candidatos_desde_inventario` sobre un
        almacenamiento concreto (el hilo de fondo usa su propia conexion)."""
        inicio_total = time.monotonic()
        if volumenes is None:
            volumenes = sorted(storage.obtener_volumes_montados())
        resolver = resolver_lnk or resolver_targets_accesos_directos
        informe: dict[str, Any] = {
            "machine_id": self.machine_id,
            "volumenes": {},
            "registrados": 0,
            "lanzables": 0,
            "segundos": 0.0,
        }
        for volumen in volumenes:
            detalle = self._registrar_volumen_desde_inventario(
                storage, volumen, incluir_winsxs, resolver, progreso
            )
            informe["volumenes"][volumen] = detalle
            informe["registrados"] += int(detalle.get("registrados", 0))
            informe["lanzables"] += int(detalle.get("lanzables", 0))
        informe["segundos"] = round(time.monotonic() - inicio_total, 3)
        return informe

    def _registrar_volumen_desde_inventario(
        self,
        storage: SystemInventoryStorage,
        volumen: str,
        incluir_winsxs: bool,
        resolver: Callable[[list[str]], dict[str, Optional[str]]],
        progreso: Optional[Callable[[dict[str, Any]], None]],
    ) -> dict[str, Any]:
        """Registra los candidatos de un volumen desde su ultimo escaneo ok."""
        from src.hands.inventory.system_inventory_storage import normalize_path

        inicio = time.monotonic()
        detalle: dict[str, Any] = {
            "scan_id": None,
            "leidos": 0,
            "omitidos_winsxs": 0,
            "omitidos_lnk_fuera_de_menu": 0,
            "descartados_inexistentes": 0,
            "lnk_resueltos": 0,
            "registrados": 0,
            "lanzables": 0,
            "por_tipo": {},
            "por_subtipo": {},
            "segundos": 0.0,
            "motivo": None,
        }
        escaneo = storage._obtener_ultimo_scan_completo_por_volumen(self.machine_id, volumen)
        if not escaneo:
            detalle["motivo"] = "sin_escaneo_completo_ok"
            detalle["segundos"] = round(time.monotonic() - inicio, 3)
            logger.info(
                "Registro de candidatos desde inventario: el volumen %s no tiene "
                "escaneo completo ok para este equipo",
                volumen,
            )
            return detalle
        scan_id = str(escaneo["scan_id"])
        detalle["scan_id"] = scan_id

        # 1) Lectura y filtrado de file_entries (solo lectura).
        ejecutables: list[dict[str, Any]] = []
        accesos_directos: list[dict[str, Any]] = []
        for lote in storage.iterar_entradas_lanzables_escaneo(scan_id, self.machine_id):
            for fila in lote:
                detalle["leidos"] += 1
                ruta = str(fila.get("absolute_path") or "")
                if not ruta:
                    continue
                if not incluir_winsxs and es_ruta_almacen_componentes(ruta):
                    detalle["omitidos_winsxs"] += 1
                    continue
                extension = str(fila.get("extension") or os.path.splitext(ruta)[1]).lower()
                if extension == ".lnk":
                    if not _lnk_en_carpeta_admitida(ruta):
                        detalle["omitidos_lnk_fuera_de_menu"] += 1
                        continue
                    accesos_directos.append(fila)
                else:
                    ejecutables.append(fila)

        # 2) Resolucion por lotes de los accesos directos.
        destinos_lnk: dict[str, Optional[str]] = {}
        if accesos_directos:
            rutas_lnk = [str(f["absolute_path"]) for f in accesos_directos]
            try:
                destinos_lnk = dict(resolver(rutas_lnk) or {})
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "No se pudieron resolver por lotes los accesos directos del "
                    "volumen %s; se resolveran uno a uno: %s",
                    volumen, exc,
                )
                destinos_lnk = {}
            detalle["lnk_resueltos"] = sum(1 for v in destinos_lnk.values() if v)
        clasificador = LaunchClassifier(preflight=self.preflight, lnk_targets=destinos_lnk)

        # 3) Clasificacion y upsert por lotes.
        pendientes: list[dict[str, Any]] = []

        def _volcar() -> None:
            if not pendientes:
                return
            escritas = storage.upsert_application_candidates(
                scan_id=scan_id,
                machine_id=self.machine_id,
                volume=volumen,
                candidates=list(pendientes),
            )
            detalle["registrados"] += int(escritas)
            pendientes.clear()
            if progreso is not None:
                try:
                    progreso({"volumen": volumen, "scan_id": scan_id, **{
                        k: detalle[k] for k in ("leidos", "registrados", "lanzables")
                    }})
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Callback de progreso del registro fallido: %s", exc)

        for fila in ejecutables + accesos_directos:
            ruta = str(fila["absolute_path"])
            normalizada = str(fila.get("normalized_path") or "") or normalize_path(ruta)
            candidate_id = _candidate_id_inventario(self.machine_id, normalizada)
            ahora = _ahora_iso()
            try:
                clasificacion = clasificador.classify_candidate(
                    {
                        "candidate_id": candidate_id,
                        "name": str(fila.get("name") or os.path.basename(ruta)),
                        "absolute_path": ruta,
                        "source": FUENTE_INVENTARIO_SQLITE,
                        "volume": volumen,
                        "last_checked_at": ahora,
                    }
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("No se pudo clasificar un candidato del inventario: %s", exc)
                detalle["descartados_inexistentes"] += 1
                continue
            if clasificacion.launch_type is None:
                # El fichero ya no existe (o no es un destino reconocible).
                detalle["descartados_inexistentes"] += 1
                continue
            subtipo = clasificacion.launch_subtype.value
            evidencia = list(clasificacion.evidencia) + [
                f"subtipo={subtipo}",
                "lanzable=true" if clasificacion.es_lanzable else EVIDENCIA_NO_LANZABLE,
                EVIDENCIA_ORIGEN_FILE_ENTRIES,
            ]
            pendientes.append(
                {
                    "candidate_id": candidate_id,
                    "name": str(fila.get("name") or os.path.basename(ruta)),
                    "absolute_path": ruta,
                    "launch_type": clasificacion.launch_type,
                    "confidence": _CONFIANZA_NUMERICA.get(clasificacion.confianza, 0.1),
                    "version": clasificacion.version,
                    "producto": clasificacion.producto,
                    "evidencia": evidencia,
                    "source": FUENTE_INVENTARIO_SQLITE,
                    "last_checked_at": ahora,
                }
            )
            if clasificacion.es_lanzable:
                detalle["lanzables"] += 1
            detalle["por_tipo"][clasificacion.launch_type] = (
                detalle["por_tipo"].get(clasificacion.launch_type, 0) + 1
            )
            detalle["por_subtipo"][subtipo] = detalle["por_subtipo"].get(subtipo, 0) + 1
            if len(pendientes) >= _TAMANO_LOTE_UPSERT:
                _volcar()
        _volcar()

        detalle["segundos"] = round(time.monotonic() - inicio, 3)
        logger.info(
            "Registro de candidatos desde inventario: volumen %s, %d leidos, "
            "%d omitidos WinSxS, %d registrados (%d lanzables) en %.1f s",
            volumen, detalle["leidos"], detalle["omitidos_winsxs"],
            detalle["registrados"], detalle["lanzables"], detalle["segundos"],
        )
        return detalle

    def _volumenes_pendientes_de_candidatos(
        self, storage: SystemInventoryStorage
    ) -> list[str]:
        """Volumenes montados cuyo ultimo escaneo completo ok del equipo actual
        aun no tiene candidatos en `application_candidates`."""
        pendientes: list[str] = []
        for volumen in sorted(storage.obtener_volumes_montados()):
            escaneo = storage._obtener_ultimo_scan_completo_por_volumen(
                self.machine_id, volumen
            )
            if not escaneo:
                continue
            if not storage.existen_candidatos_de_escaneo(
                self.machine_id, str(escaneo["scan_id"])
            ):
                pendientes.append(volumen)
        return pendientes

    def programar_registro_candidatos_inventario(
        self, esperar_a: Optional[Any] = None
    ) -> threading.Thread:
        """
        Lanza en un hilo daemon el registro de candidatos desde el inventario.

        Si se pasa `esperar_a` (la `EjecucionPrimerInventario` del primer
        inventario), espera a que termine (`esperar()`). Despues registra solo
        los volumenes montados cuyo ultimo escaneo completo ok aun no tiene
        candidatos. El hilo usa su propia conexion SQLite y nunca propaga
        excepciones: los fallos se registran en el log. Devuelve el hilo.
        """

        def _trabajo() -> None:
            storage_hilo: Optional[SystemInventoryStorage] = None
            try:
                if esperar_a is not None:
                    esperar_a.esperar()
                ruta_db = getattr(self.storage, "db_path", None)
                storage_hilo = (
                    SystemInventoryStorage(ruta_db) if ruta_db is not None else self.storage
                )
                pendientes = self._volumenes_pendientes_de_candidatos(storage_hilo)
                if not pendientes:
                    logger.info(
                        "Registro de candidatos desde inventario: no hay volumenes pendientes"
                    )
                    return
                informe = self._registrar_desde_inventario(storage_hilo, volumenes=pendientes)
                logger.info(
                    "Registro de candidatos desde inventario terminado: %d registrados "
                    "(%d lanzables) en %d volumen(es), %.1f s",
                    informe["registrados"], informe["lanzables"],
                    len(informe["volumenes"]), informe["segundos"],
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "Fallo el registro de candidatos desde el inventario: %s", exc
                )
            finally:
                if storage_hilo is not None and storage_hilo is not self.storage:
                    try:
                        storage_hilo.close()
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("No se pudo cerrar la conexion del registro: %s", exc)

        hilo = threading.Thread(
            target=_trabajo,
            name="jarvis-registro-candidatos-inventario",
            daemon=True,
        )
        hilo.start()
        return hilo

    def _candidatos_locales_por_nombre(
        self, nombre: str, limite: int = 10
    ) -> list[dict[str, Any]]:
        """
        Candidatos de `application_candidates` del equipo actual para un nombre,
        sin falsas ambiguedades:

        - pide hasta 100 filas por subcadena de nombre;
        - descarta las marcadas `lanzable=false` en la evidencia (las filas
          antiguas sin esa marca se conservan);
        - si hay filas cuyo nombre sin extension coincide exactamente con el
          pedido (sin mayusculas ni acentos), se queda solo con esas;
        - entre filas con el mismo nombre de fichero aplica la semantica de
          PATH (gana la primera carpeta de PATH que lo contiene); si ninguna
          esta en PATH las conserva todas (ambiguedad real).

        Devuelve como mucho `limite` filas en el orden del almacenamiento.
        """
        filas = self.storage.buscar_candidatos_registrados(
            machine_id=self.machine_id,
            name=nombre,
            limite=100,
        )
        filas = [
            f for f in filas
            if EVIDENCIA_NO_LANZABLE not in [str(e) for e in (f.get("evidencia") or [])]
        ]
        pedido = _nombre_comparable(nombre)
        exactas = [f for f in filas if _nombre_comparable(f.get("name")) == pedido]
        if exactas:
            filas = exactas
        filas = _aplicar_semantica_path(filas)
        return filas[: max(0, int(limite))]

    # ------------------------------------------------------------------ #
    # Resolucion de aplicacion por nombre: catalogo global + SQLite local
    # (unidad 3.8.5.1.4.11.6)
    # ------------------------------------------------------------------ #

    def resolver_aplicacion_por_nombre(
        self,
        nombre: str,
        incluir_preflight: bool = True,
    ) -> Optional[DiscoveredCandidate]:
        """
        Resuelve una aplicacion por nombre siguiendo el contrato de
        3.8.5.1.4.11.6:

        1. Consulta primero el catalogo global (entities.json /
           ApplicationManager).
        2. Si no esta en el catalogo, consulta application_candidates de
           SQLite filtrando por machine_id actual, nombre y volumenes
           montados.
        3. Si se encuentra un candidato local, lo auto-registra en
           entities.json y continua por preflight.
        4. Revalida la ruta ejecutable en el SO antes de considerar valida.

        La ruta guardada en entities.json es una observacion global del
        destino: nunca se asume vigente en el equipo actual por el mero
        hecho de existir en el catalogo. Siempre se obtiene la ruta
        ejecutable actual desde system_inventory.sqlite3 filtrando por
        machine_id y volumenes montados, y se revalida en el SO.

        No lanza la aplicacion ni abre ninguna ventana. Retorna None si no
        se encuentra o no es valida tras la revalidacion.
        """
        if not nombre or not isinstance(nombre, str):
            return None
        nombre = nombre.strip()
        if not nombre:
            return None

        # ------------------------------------------------------------------
        # Paso 1: Catalogo global (entities.json / ApplicationManager).
        # ------------------------------------------------------------------
        app = self.app_manager.get_application(nombre)
        if app is not None:
            ejecutable = str(getattr(app, "executable", None) or "").strip()
            if ejecutable:
                # Obtener la ruta vigente desde SQLite (filtrado por
                # machine_id y volumenes montados), no asumir la del catalogo.
                candidatos_sqlite = self._candidatos_locales_por_nombre(
                    nombre, limite=10
                )
                for c in candidatos_sqlite:
                    ruta = str(c.get("absolute_path") or "").strip()
                    if not ruta or not os.path.isfile(ruta):
                        continue
                    volumen = str(c.get("volume") or "")
                    revalidacion = self.storage.revalidar_destino_aplicacion(
                        self.machine_id, volumen, ruta
                    )
                    if not revalidacion.get("valido"):
                        continue
                    preflight_decision = None
                    if incluir_preflight:
                        try:
                            preflight_decision = (
                                self.clasificador.validar_destino_antes_de_lanzar(
                                    ruta
                                )
                            )
                        except Exception:
                            preflight_decision = {
                                "valid": False,
                                "reason": "Error al validar destino con preflight",
                                "destination": ruta,
                            }
                    return DiscoveredCandidate(
                        candidate_id=str(c.get("candidate_id") or ruta),
                        name=str(c.get("name") or nombre),
                        absolute_path=ruta,
                        destination=ruta,
                        volume=volumen,
                        launch_type=str(c.get("launch_type") or ""),
                        launch_subtype="desconocido",
                        es_lanzable=True,
                        evidencia=list(c.get("evidencia") or []),
                        confianza=str(c.get("confianza") or CONFIANZA_NINGUNA),
                        version=c.get("version"),
                        producto=c.get("producto"),
                        fuente="catalogo_conocido",
                        ultima_comprobacion=str(
                            c.get("ultima_comprobacion") or ""
                        ),
                        disponible=True,
                        preflight_decision=preflight_decision,
                    )
            # El catalogo conoce la app pero no hay ruta valida en SQLite
            return None

        # ------------------------------------------------------------------
        # Paso 2: No esta en el catalogo global, consultar SQLite local.
        # ------------------------------------------------------------------
        candidatos_sqlite = self._candidatos_locales_por_nombre(nombre, limite=10)

        for c in candidatos_sqlite:
            ruta = str(c.get("absolute_path") or "").strip()
            if not ruta or not os.path.isfile(ruta):
                continue

            # Revalidar en el SO antes de considerar valida.
            volumen = str(c.get("volume") or "")
            revalidacion = self.storage.revalidar_destino_aplicacion(
                self.machine_id, volumen, ruta
            )
            if not revalidacion.get("valido"):
                continue

            # ------------------------------------------------------------------
            # Paso 3: Auto-registrar en entities.json (catalogo global).
            # ------------------------------------------------------------------
            candidato = DiscoveredCandidate(
                candidate_id=str(c.get("candidate_id") or ruta),
                name=str(c.get("name") or nombre),
                absolute_path=ruta,
                destination=ruta,
                volume=volumen,
                launch_type=str(c.get("launch_type") or ""),
                launch_subtype="desconocido",
                es_lanzable=True,
                evidencia=list(c.get("evidencia") or []),
                confianza=str(c.get("confianza") or CONFIANZA_NINGUNA),
                version=c.get("version"),
                producto=c.get("producto"),
                fuente=str(c.get("fuente") or "application_candidates_sqlite"),
                ultima_comprobacion=str(c.get("ultima_comprobacion") or ""),
                disponible=True,
            )

            identidad = calcular_identidad_estable(candidato)
            registro = construir_registro_minimo_aplicacion(candidato, identidad)
            faltantes = validar_registro_minimo_aplicacion(registro)
            if not faltantes:
                entidad_nueva = Entity.from_dict(registro.a_dict_entidad())
                existente = self.app_manager.memory_manager.get_entity(
                    entidad_nueva.id
                )
                if existente is not None:
                    fusionada = _fusionar_entidad_existente(
                        existente.to_dict(), entidad_nueva.to_dict()
                    )
                    entidad_para_guardar = Entity.from_dict(fusionada)
                else:
                    entidad_para_guardar = entidad_nueva
                self.app_manager.memory_manager.save_entity(entidad_para_guardar)

            # ------------------------------------------------------------------
            # Paso 4: Preflight (sin lanzar).
            # ------------------------------------------------------------------
            preflight_decision = None
            if incluir_preflight:
                try:
                    preflight_decision = (
                        self.clasificador.validar_destino_antes_de_lanzar(ruta)
                    )
                except Exception:
                    preflight_decision = {
                        "valid": False,
                        "reason": "Error al validar destino con preflight",
                        "destination": ruta,
                    }

            return DiscoveredCandidate(
                candidate_id=candidato.candidate_id,
                name=candidato.name,
                absolute_path=ruta,
                destination=ruta,
                volume=volumen,
                launch_type=candidato.launch_type or "",
                launch_subtype="desconocido",
                es_lanzable=True,
                evidencia=list(candidato.evidencia),
                confianza=candidato.confianza,
                version=candidato.version,
                producto=candidato.producto,
                fuente=candidato.fuente,
                ultima_comprobacion=candidato.ultima_comprobacion,
                disponible=True,
                preflight_decision=preflight_decision,
            )

        return None

    # ------------------------------------------------------------------ #
    # Resolucion de aplicacion por nombre con desambiguacion
    # (unidad 3.8.5.1.4.11.7)
    # ------------------------------------------------------------------ #

    def resolver_aplicacion_por_nombre_con_desambiguacion(
        self,
        nombre: str,
        incluir_preflight: bool = True,
    ) -> ResultadoResolucionCandidatos:
        """
        Resuelve una aplicacion por nombre integrando el catalogo global
        (`ApplicationManager` / `entities.json`: identidad, nombres y aliases
        primero) con la resolucion de instalacion local
        (`ApplicationDiscovery` / SQLite).

        Flujo (3.8.5.1.4.11.7):

        1. Consulta el catalogo global primero para obtener la identidad,
           nombres y aliases de la entidad global.
        2. Consulta `application_candidates` de SQLite filtrado por el
           `machine_id` actual y el nombre para resolver la instalacion local.
        3. Cada candidato local se revalida en el SO y se pasa por
           `ApplicationPreflight` (obligatorio, sin lanzar).
        4. Si hay varios destinos locales plausibles, se mantienen todas las
           alternativas y se senala `ambiguo=True` /
           `requiere_desambiguacion=True` (reutiliza la senal de
           3.8.5.1.4.9.3); no se elige silenciosamente.
        5. Si la aplicacion no esta en el catalogo global y existe exactamente
           un destino local valido, se auto-registra en `entities.json`
           (upsert idempotente de 3.8.5.1.4.11.5).
        6. No crea rutas paralelas de Brain/Planner/Executor.

        No lanza aplicaciones ni abre ventanas.
        """
        if not nombre or not isinstance(nombre, str):
            return ResultadoResolucionCandidatos(
                candidatos=[], ambiguo=False, motivo_ambiguedad=None,
                alternativas=[], requiere_desambiguacion=False,
                fuente_autoritaria=None,
            )
        nombre = nombre.strip()
        if not nombre:
            return ResultadoResolucionCandidatos(
                candidatos=[], ambiguo=False, motivo_ambiguedad=None,
                alternativas=[], requiere_desambiguacion=False,
                fuente_autoritaria=None,
            )

        # ------------------------------------------------------------------
        # Paso 1: identidad global primero (catalogo conocido).
        # ------------------------------------------------------------------
        app_conocimiento = self.app_manager.get_application(nombre)
        en_catalogo = app_conocimiento is not None
        fuente_autoritaria = FUENTE_CATALOGO if en_catalogo else None

        # ------------------------------------------------------------------
        # Paso 2: candidatos locales de SQLite (instalacion local real).
        # ------------------------------------------------------------------
        try:
            filas = self._candidatos_locales_por_nombre(nombre, limite=10)
        except (OSError, PermissionError, sqlite3.Error):
            filas = []
        except Exception:  # noqa: BLE001
            filas = []

        validos: list[DiscoveredCandidate] = []
        ahora = _ahora_iso()
        for fila in filas:
            ruta = str(fila.get("absolute_path") or "").strip()
            volumen = str(fila.get("volume") or "")
            if not ruta or not os.path.isfile(ruta):
                continue
            # Revalidacion real en el SO antes de considerar el destino.
            try:
                revalidacion = self.storage.revalidar_destino_aplicacion(
                    self.machine_id, volumen, ruta
                )
            except Exception:
                revalidacion = None
            if not isinstance(revalidacion, dict) or not revalidacion.get("valido"):
                continue

            # Preflight obligatorio antes de cualquier lanzamiento.
            preflight_decision = None
            preflight_ok = True
            if incluir_preflight:
                try:
                    preflight_decision = (
                        self.clasificador.validar_destino_antes_de_lanzar(ruta)
                    )
                except Exception:
                    preflight_decision = {
                        "valid": False,
                        "reason": "Error al validar destino con preflight",
                        "destination": ruta,
                    }
                preflight_ok = (
                    bool(preflight_decision.get("valid"))
                    if isinstance(preflight_decision, dict)
                    else False
                )
            if not preflight_ok:
                continue

            candidato = DiscoveredCandidate(
                candidate_id=str(fila.get("candidate_id") or ruta),
                name=str(fila.get("name") or nombre),
                absolute_path=ruta,
                destination=ruta,
                volume=volumen,
                launch_type=str(fila.get("launch_type") or ""),
                launch_subtype="desconocido",
                es_lanzable=True,
                evidencia=list(fila.get("evidencia") or []),
                confianza=str(fila.get("confianza") or CONFIANZA_NINGUNA),
                version=fila.get("version"),
                producto=fila.get("producto"),
                fuente=(
                    FUENTE_CATALOGO if en_catalogo
                    else str(fila.get("fuente") or "application_candidates_sqlite")
                ),
                ultima_comprobacion=str(fila.get("ultima_comprobacion") or ahora),
                disponible=True,
                preflight_decision=preflight_decision,
            )
            validos.append(candidato)

        # ------------------------------------------------------------------
        # Paso 3: varios destinos locales plausibles -> ambiguedad explicita.
        # ------------------------------------------------------------------
        if not validos:
            return ResultadoResolucionCandidatos(
                candidatos=[], ambiguo=False, motivo_ambiguedad=None,
                alternativas=[], requiere_desambiguacion=False,
                fuente_autoritaria=fuente_autoritaria,
            )

        if len(validos) > 1:
            return ResultadoResolucionCandidatos(
                candidatos=list(validos),
                ambiguo=True,
                motivo_ambiguedad=(
                    f"Se encontraron {len(validos)} destinos locales plausibles "
                    f"para '{nombre}' sin evidencia que permita elegir uno de "
                    f"forma inequ\u00edvoca"
                ),
                alternativas=list(validos),
                requiere_desambiguacion=True,
                fuente_autoritaria=fuente_autoritaria,
            )

        # ------------------------------------------------------------------
        # Paso 4: exactamente un destino valido -> resolucion unica.
        # ------------------------------------------------------------------
        candidato = validos[0]

        # Si no esta en el catalogo global, auto-registrar en entities.json.
        if not en_catalogo:
            identidad = calcular_identidad_estable(candidato)
            registro = construir_registro_minimo_aplicacion(candidato, identidad)
            faltantes = validar_registro_minimo_aplicacion(registro)
            if not faltantes:
                try:
                    entidad_nueva = Entity.from_dict(registro.a_dict_entidad())
                    existente = self.app_manager.memory_manager.get_entity(
                        entidad_nueva.id
                    )
                    if existente is not None:
                        fusionada = _fusionar_entidad_existente(
                            existente.to_dict(), entidad_nueva.to_dict()
                        )
                        entidad_para_guardar = Entity.from_dict(fusionada)
                    else:
                        entidad_para_guardar = entidad_nueva
                    self.app_manager.memory_manager.save_entity(entidad_para_guardar)
                except Exception:  # noqa: BLE001
                    # El auto-registro no bloquea la resolucion local valida.
                    pass

        return ResultadoResolucionCandidatos(
            candidatos=[candidato],
            ambiguo=False,
            motivo_ambiguedad=None,
            alternativas=[],
            requiere_desambiguacion=False,
            fuente_autoritaria=fuente_autoritaria,
        )

    # ------------------------------------------------------------------ #
    # Estado vigente de destinos (3.8.5.1.4.9.4)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _destino_compruebe_en_disco(destino: Optional[str]) -> bool:
        """True si el destino es una ruta local absoluta cuya existencia y
        acceso pueden comprobarse directamente en el sistema de archivos.

        Se excluyen las URIs, esquemas no locales y paquetes/bundles, que no
        resuelven a un archivo de disco comprobable con ``os.path.exists``."""
        if not destino or not isinstance(destino, str):
            return False
        d = destino.strip()
        if not d:
            return False
        if ":" in d and not _es_ruta_windows(d):
            return False
        return os.path.isabs(d)

    def _existe_destino_vigente(self, candidato: dict[str, Any], destino: str) -> bool:
        """Comprueba si el destino sigue siendo accesible en el equipo.

        Para candidatos del inventario persistente, revalida mediante
        ``SystemInventoryStorage.revalidar_destino_aplicacion``, que realiza
        la comprobacion real en el sistema de archivos y actualiza
        ``last_checked_at`` de la entrada (su estado persistido). Para el
        resto de fuentes se comprueba directamente con ``os.path.exists``.
        Devuelve False si el destino ya no es accesible.
        """
        if not destino:
            return False
        if bool(candidato.get("esta_en_inventario", False)) and candidato.get("volume"):
            try:
                resultado = self.storage.revalidar_destino_aplicacion(
                    self.machine_id, str(candidato["volume"]), destino
                )
            except Exception:
                resultado = None
            if isinstance(resultado, dict) and resultado.get("scan_id") is not None:
                return bool(resultado.get("valido"))
        return os.path.exists(destino)

    def _candidato_inaccesible(
        self, candidato: dict[str, Any], destino: str, ahora: str
    ) -> DiscoveredCandidate:
        """Construye el registro de estado actualizado de un candidato cuyo
        destino ya no es accesible: ``disponible=False``, ultima comprobacion
        y evidencia de inaccesibilidad. No se intenta su ruta ni se valida
        con preflight la ruta obsoleta."""
        return DiscoveredCandidate(
            candidate_id=str(candidato.get("candidate_id") or destino or ""),
            name=str(candidato.get("name", "")),
            absolute_path=destino,
            destination=destino,
            fuente=str(candidato.get("source", FUENTE_INVENTARIO) or FUENTE_INVENTARIO),
            volume=str(candidato.get("volume")) if candidato.get("volume") else None,
            esta_en_inventario=bool(candidato.get("esta_en_inventario", False)),
            disponible=False,
            ultima_comprobacion=ahora,
            razon="ruta_destino_inaccesible",
            advertencias=["ruta_destino_inaccesible"],
            evidencia=[f"ruta_no_accesible_en_disco:{ahora}"],
            preflight_decision=None,
        )

    # ------------------------------------------------------------------ #
    # Fuentes primarias existentes (reutilizadas)
    # ------------------------------------------------------------------ #

    def _fuentes_primarias(
        self,
        limite_por_fuente: int,
        nombre_filtro: Optional[str] = None,
        variantes: Optional[VariantesBusqueda] = None,
    ) -> list[dict[str, Any]]:
        """
        Recolecta candidatos de las fuentes de descubrimiento existentes del SO,
        en orden: menu de aplicaciones (Get-StartApps, .lnk, AppX, registro de
        desinstaladores), rutas PATH y App Paths del registro.

        Cada fuente se lee de forma independiente y resiliente: el fallo de una
        no interrumpe las demas.

        `nombre_filtro` limita la recoleccion a entradas cuyo nombre lo
        contiene (sin distinguir mayusculas). El filtro se aplica ANTES de los
        limites por fuente: sin el, una busqueda por nombre solo veria las
        primeras entradas del menu Inicio y de PATH, y aplicaciones como
        "Microsoft Edge" o "Calculadora" quedarian fuera del limite.
        """
        recolectados: list[dict[str, Any]] = []
        filtro = (nombre_filtro or "").strip().casefold() or None

        # `variantes` (aplicaciones integradas de Windows) amplia el filtro sin
        # depender del idioma del sistema: el nombre en el otro idioma (igual
        # exacto), la familia de paquete del AUMID y el nombre del .exe.
        def _coincide(nombre_entrada: Any, app_id: Any = None) -> bool:
            if filtro is None or filtro in str(nombre_entrada or "").casefold():
                return True
            if variantes is None:
                return False
            return (
                variantes.coincide_nombre(str(nombre_entrada or ""))
                or variantes.coincide_app_id(app_id)
                or variantes.coincide_ejecutable(str(nombre_entrada or ""))
            )

        # 1) CalibrationManager: menu de aplicaciones, .lnk menu Inicio,
        #    paquetes AppX y registro de desinstaladores (fuente existente).
        try:
            apps = self.calibration.discover_applications() or []
            apps = [a for a in apps if _coincide(a.get("name", ""), a.get("app_id"))]
            for app in apps[:limite_por_fuente]:
                nombre = str(app.get("name", "")).strip()
                path = str(app.get("path", "")).strip()
                fuente_app = str(app.get("source", "")).strip().casefold()
                if fuente_app in ("start_menu", "menu_inicio"):
                    fuente = FUENTE_START_MENU
                elif fuente_app == "appx":
                    fuente = FUENTE_APPX
                elif fuente_app == "uninstall_registry":
                    fuente = FUENTE_UNINSTALL_REGISTRY
                else:
                    fuente = fuente_app or FUENTE_START_MENU
                if nombre:
                    recolectados.append(
                        {
                            "candidate_id": path or nombre,
                            "name": nombre,
                            "absolute_path": path or None,
                            "destination": path or None,
                            "source": fuente,
                            "app_id": str(app.get("app_id", "")).strip() or None,
                            "arguments": str(app.get("arguments", "")).strip() or None,
                            "volume": self._volumen_de(path) if path else None,
                        }
                    )
        except Exception:
            # La fuente de menu de aplicaciones no esta disponible; se sigue
            # con PATH y App Paths.
            pass

        # 2) Rutas registradas en PATH (primera capa de cada carpeta, sin
        #    busqueda recursiva por el disco, segun diseno 3.8.1.4).
        try:
            raw_path = os.environ.get("PATH", "")
            dirs = [d for d in raw_path.split(os.pathsep) if d]
            vistos_exe: set[str] = set()
            # Semantica de PATH: un comando se resuelve con la PRIMERA carpeta
            # que lo contiene; las copias con el mismo nombre en carpetas
            # posteriores (C:\Windows\notepad.exe tras System32) quedan
            # ocultas y no son destinos alternativos.
            vistos_nombres: set[str] = set()
            for directory in dirs:
                if not os.path.isdir(directory):
                    continue
                try:
                    for entry in os.listdir(directory):
                        if not entry.lower().endswith(".exe"):
                            continue
                        if not _coincide(entry):
                            continue
                        if entry.casefold() in vistos_nombres:
                            continue
                        ruta = os.path.join(directory, entry)
                        clave = os.path.normcase(os.path.abspath(ruta))
                        if clave in vistos_exe:
                            continue
                        vistos_exe.add(clave)
                        vistos_nombres.add(entry.casefold())
                        if len(recolectados) >= limite_por_fuente * 2:
                            break
                        recolectados.append(
                            {
                                "candidate_id": ruta,
                                "name": entry,
                                "absolute_path": ruta,
                                "destination": ruta,
                                "source": FUENTE_PATH,
                                "volume": self._volumen_de(ruta),
                            }
                        )
                except (OSError, PermissionError):
                    continue
                if len(recolectados) >= limite_por_fuente * 2:
                    break
        except Exception:
            pass

        # 3) App Paths del registro de Windows (HKCU y HKLM).
        if os.name == "nt":
            try:
                import winreg  # type: ignore

                raices = [
                    (0x80000001, r"Software\Microsoft\Windows\CurrentVersion\App Paths"),  # HKEY_CURRENT_USER
                    (0x80000002, r"Software\Microsoft\Windows\CurrentVersion\App Paths"),  # HKEY_LOCAL_MACHINE
                ]
                for hive, root in raices:
                    try:
                        with winreg.OpenKey(hive, root) as key:
                            index = 0
                            while True:
                                try:
                                    exe_name = winreg.EnumKey(key, index)
                                except OSError:
                                    break
                                index += 1
                                if not _coincide(exe_name):
                                    continue
                                try:
                                    with winreg.OpenKey(key, exe_name) as subkey:
                                        path, _ = winreg.QueryValueEx(subkey, "")
                                except OSError:
                                    path = ""
                                if path and len(recolectados) < limite_por_fuente * 2:
                                    recolectados.append(
                                        {
                                            "candidate_id": path,
                                            "name": exe_name,
                                            "absolute_path": path,
                                            "destination": path,
                                            "source": FUENTE_APP_PATHS,
                                            "volume": self._volumen_de(path),
                                        }
                                    )
                    except OSError:
                        continue
            except Exception:
                pass

        return recolectados

    @staticmethod
    def _dedup_por_destino(
        candidatos: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """
        Deduplica candidatos por destino real (ruta normalizada o URI), no solo
        por nombre. Para cada destino conserva la fuente de mayor precedencia
        segun ``_PRECEDENCIA_FUENTE`` (3.8.5.1.4.9.2: abierta > catalogo >
        nativas > inventario). Las instalaciones distintas con rutas distintas
        se conservan todas.
        """
        mejores: dict[str, dict[str, Any]] = {}
        sueltos: list[dict[str, Any]] = []
        for c in candidatos:
            destino = c.get("destination") or c.get("absolute_path")
            fuente = str(c.get("source", "")).strip()
            clave = _clave_destino(destino)
            if clave is None:
                sueltos.append(c)
                continue
            existente = mejores.get(clave)
            if existente is None:
                mejores[clave] = c
            else:
                prioridad_nueva = _PRECEDENCIA_FUENTE.get(fuente, 99)
                prioridad_vieja = _PRECEDENCIA_FUENTE.get(
                    str(existente.get("source", "")).strip(), 99
                )
                if prioridad_nueva < prioridad_vieja:
                    mejores[clave] = c
        return list(mejores.values()) + sueltos

    # ------------------------------------------------------------------ #
    # Complemento de inventario (fuente complementaria, solo faltantes)
    # ------------------------------------------------------------------ #

    def _complemento_inventario(
        self,
        nombres_cubiertos: set[str],
        destinos_cubiertos: set[str],
        limite_por_fuente: int,
        fuentes_consultadas: list[str],
    ) -> list[DiscoveredCandidate]:
        """
        Consulta el inventario persistente como fuente complementaria para
        localizar destinos faltantes: candidatos .exe/.lnk cuyo nombre o destino
        no fue cubierto por las fuentes primarias.

        Lectura sola; no modifica la base de datos del inventario.
        """
        self.verificar_aislamiento_inventario()
        if not self.inventario_utilizable_para_maquina_actual:
            # 3.8.5.1.4.9.7: el inventario pertenece a otro equipo (base de
            # datos copiada a otro host); no se consultan ni se usan sus
            # destinos hasta reescanear el equipo actual.
            return []
        try:
            self.storage.connect()
        except Exception:
            return []

        try:
            candidatos_raw: list[dict[str, Any]] = []
            for ext in _EXTENSIONS_CANDIDATOS:
                try:
                    entradas = self.storage.search(
                        machine_id=self.machine_id,
                        extension=ext,
                        tipo=EntryType.FILE.value,
                        disponible=True,
                        limit=limite_por_fuente,
                        solo_volumes_montados=True,
                    )
                except Exception:
                    continue
                for e in entradas:
                    nombre = str(e.get("name", "")).casefold()
                    destino = str(e.get("absolute_path", "")).casefold()
                    if nombre in nombres_cubiertos or destino in destinos_cubiertos:
                        continue
                    candidatos_raw.append(
                        {
                            "candidate_id": str(e.get("absolute_path", "")),
                            "name": str(e.get("name", "")),
                            "absolute_path": str(e.get("absolute_path", "")),
                            "destination": str(e.get("absolute_path", "")),
                            "source": FUENTE_INVENTARIO,
                            "volume": str(e.get("volume", "")) or None,
                            "last_checked_at": str(e.get("last_checked_at", "")),
                        }
                    )
                    if len(candidatos_raw) >= limite_por_fuente:
                        break
                if len(candidatos_raw) >= limite_por_fuente:
                    break
        finally:
            try:
                self.storage.close()
            except Exception:
                pass

        if not candidatos_raw:
            return []

        return self._clasificar_y_validar(
            candidatos_raw,
            fuente_defecto=FUENTE_INVENTARIO,
            fuentes_consultadas=list(fuentes_consultadas) + [FUENTE_INVENTARIO],
            esta_en_inventario=True,
        )

    # ------------------------------------------------------------------ #
    # Clasificacion y validacion (sin lanzar)
    # ------------------------------------------------------------------ #

    def _clasificar_y_validar(
        self,
        candidatos: list[dict[str, Any]],
        fuente_defecto: Optional[str] = None,
        fuentes_consultadas: Optional[list[str]] = None,
        esta_en_inventario: bool = False,
    ) -> list[DiscoveredCandidate]:
        """
        Clasifica cada candidato con `LaunchClassifier` y valida su destino con
        `ApplicationPreflight.validate_launch_destination` (sin lanzar).

        3.8.5.1.4.9.6: ademas pasa cada candidato por `ApplicationPreflight.check()`
        (politica completa de pre-lanzamiento: nombres bloqueados, app IDs
        bloqueados, login requerido, recursos, manifest de elevacion y uiAccess),
        almacenando el resultado en `preflight_policy`. No lanza aplicaciones.

        `fuente_defecto` se usa cuando el candidato no trae fuente propia.
        """
        descubiertos: list[DiscoveredCandidate] = []
        fuentes = list(fuentes_consultadas or [])
        for c in candidatos:
            destino = c.get("absolute_path") or c.get("destination")
            fuente = str(c.get("source", "") or fuente_defecto or FUENTE_INVENTARIO).strip()

            clasificacion = self.clasificador.classify_candidate(c)

            # Paquete UWP descubierto por app_id (AUMID) sin ruta de archivo:
            # el preflight del target (check_launch_target con TARGET_AUMID)
            # validara el app_id en shell:AppsFolder. No se descarta aqui.
            app_id = str(c.get("app_id") or "").strip()
            if app_id and "!" in app_id and not clasificacion.destination:
                clasificacion.app_id = app_id
                clasificacion.launch_type = LaunchType.PAQUETE.value
                clasificacion.es_lanzable = True
                preflight_decision = {
                    "valid": True,
                    "launch_type": LaunchType.PAQUETE.value,
                    "destination": app_id,
                    "reason": "Paquete UWP por app_id (AUMID); preflight del target lo valida",
                }
            else:
                # Validacion de destino con preflight (solo lectura, no lanza).
                preflight_decision: Optional[dict] = None
                if clasificacion.destination:
                    try:
                        preflight_decision = self.clasificador.validar_destino_antes_de_lanzar(
                            clasificacion.destination
                        )
                    except Exception:
                        preflight_decision = {
                            "valid": False,
                            "launch_type": None,
                            "destination": clasificacion.destination,
                            "reason": "Error al validar destino con preflight",
                        }

            # 3.8.5.1.4.9.6: preflight completo de politica sobre el candidato.
            preflight_policy: Optional[dict] = None
            try:
                preflight_policy = self.ejecutar_preflight_sobre_candidato(c, clasificacion)
            except Exception:
                preflight_policy = {
                    "allowed": False,
                    "reason": "Error al ejecutar preflight completo sobre el candidato",
                    "confidence": "high",
                    "blocked_by": "preflight_error",
                    "availability": "unknown",
                }

            descubiertos.append(
                DiscoveredCandidate.from_classification(
                    clasificacion,
                    fuente=fuente,
                    destino_original=destino,
                    preflight_decision=preflight_decision,
                    preflight_policy=preflight_policy,
                    fuentes_consultadas=list(fuentes),
                    esta_en_inventario=bool(c.get("esta_en_inventario", esta_en_inventario)),
                )
            )
        return descubiertos

    # ------------------------------------------------------------------ #
    # Preflight completo de politica (3.8.5.1.4.9.6)
    # ------------------------------------------------------------------ #

    def ejecutar_preflight_sobre_candidato(
        self,
        candidato_raw: dict[str, Any],
        clasificacion: LaunchClassification,
    ) -> dict[str, Any]:
        """
        Pasa un candidato por `ApplicationPreflight.check()` (politica completa
        de pre-lanzamiento), sin lanzar la aplicacion ni verificar procesos/
        ventanas (eso corresponde a 3.8.5.4-3.8.5.6).

        Aplica las politicas existentes: nombres bloqueados, app IDs bloqueados,
        login requerido, recursos no disponibles, manifest de elevacion y uiAccess.
        Retorna el dict estructurado de `PreflightResult.to_dict()` con claves
        como `allowed`, `blocked_by`, `reason`, `requires_elevation`, etc.
        """
        nombre = str(clasificacion.name or candidato_raw.get("name", "")).strip()
        ejecutable = str(
            clasificacion.absolute_path
            or clasificacion.destination
            or candidato_raw.get("absolute_path")
            or candidato_raw.get("destination")
            or ""
        ).strip()

        # Si el destino es una URI de aplicacion admitida, pasarla como url para
        # que preflight la valide por esquema (no requiere archivo en disco).
        destino_bruto = str(
            clasificacion.destination
            or candidato_raw.get("destination")
            or ""
        ).strip()
        url = (
            destino_bruto
            if ApplicationPreflight._uri_scheme(destino_bruto)
            else ""
        )

        application = {
            "name": nombre,
            "app_id": ejecutable,
            "login_required": None,
            "logged_in": None,
            "resources_available": None,
            "url": url,
        }
        return self.preflight.check(application)

    def filtrar_por_preflight_policy(
        self, candidatos: list[DiscoveredCandidate]
    ) -> list[DiscoveredCandidate]:
        """
        Retorna solo los candidatos autorizados por el preflight completo
        (`preflight_policy["allowed"] is True`).

        Los bloqueados por politica (`allowed=False`) se excluyen; su
        `preflight_policy` conserva `blocked_by` y `reason` para consulta.
        No lanza ninguna aplicacion.
        """
        return [
            c
            for c in candidatos
            if c.preflight_policy is not None
            and c.preflight_policy.get("allowed") is True
        ]

    # ------------------------------------------------------------------ #
    # Deduplicacion por identidad y destino real (.7.7)
    # ------------------------------------------------------------------ #

    def _clave_destino_candidato(self, c: DiscoveredCandidate) -> Optional[str]:
        """Clave de deduplicacion para un candidato ya clasificado:
        ruta normalizada si existe en disco, o la URI para tipos sin archivo."""
        destino = c.destination
        launch_type = c.launch_type
        if not destino or not isinstance(destino, str):
            return None
        d = destino.strip()
        if not d:
            return None
        if launch_type in (
            LaunchType.URI_APLICACION.value,
            LaunchType.LANZADOR.value,
        ):
            return d.casefold()
        if ":" in d and not _es_ruta_windows(d):
            return d.casefold()
        if not os.path.exists(d):
            return None
        try:
            return os.path.normcase(os.path.abspath(d))
        except (OSError, ValueError):
            return None

    @staticmethod
    def _puntos_confianza(confianza: str) -> int:
        return {
            "alta": 3,
            "media": 2,
            "baja": 1,
            "ninguna": 0,
        }.get(confianza or "ninguna", 0)

    def deduplicar_por_destino_real(
        self, candidatos: list[DiscoveredCandidate]
    ) -> list[DiscoveredCandidate]:
        """
        Deduplica una lista de `DiscoveredCandidate` ya clasificados por
        identidad y destino real, no solo por nombre (.7.7).

        Requisitos:
        - Mismo destino real (ruta normalizada o URI): se conserva el
          candidato con mayor confianza y, en caso de empate, mayor evidencia.
          No se fusionan instalaciones distintas.
        - Rutas distintas (instalaciones distintas): se conservan todas.
        - Candidatos sin destino identificable se conservan como sueltos.
        - El resultado queda ordenado por confianza descendente y evidencia.
        """
        grupos: dict[str, list[DiscoveredCandidate]] = {}
        sueltos: list[DiscoveredCandidate] = []
        for c in candidatos:
            clave = self._clave_destino_candidato(c)
            if clave is None:
                sueltos.append(c)
            else:
                grupos.setdefault(clave, []).append(c)

        resultado: list[DiscoveredCandidate] = []
        for clave, grupo in grupos.items():
            mejor = max(
                grupo,
                key=lambda c: (self._puntos_confianza(c.confianza), len(c.evidencia)),
            )
            resultado.append(mejor)
        resultado.extend(sueltos)

        resultado.sort(
            key=lambda c: (
                self._puntos_confianza(c.confianza),
                len(c.evidencia),
            ),
            reverse=True,
        )
        return resultado

    # ------------------------------------------------------------------ #
    # Utilidades
    # ------------------------------------------------------------------ #

    @staticmethod
    def _volumen_de(ruta: Optional[str]) -> Optional[str]:
        if not ruta:
            return None
        try:
            p = Path(ruta)
            if os.name == "nt":
                drive = p.drive
                return drive.upper() if drive else None
            return str(p.anchor)
        except (OSError, ValueError):
            return None


def _clave_destino(destino: Optional[str]) -> Optional[str]:
    """Clave de deduplicacion: ruta normalizada si existe en disco, o la URI."""
    if not destino or not isinstance(destino, str):
        return None
    d = destino.strip()
    if not d:
        return None
    # URIs: clave casefold del esquema+ruta (no hay archivo en disco).
    if ":" in d and not _es_ruta_windows(d):
        return d.casefold()
    if not os.path.exists(d):
        return None
    try:
        return os.path.normcase(os.path.abspath(d))
    except (OSError, ValueError):
        return None


def _es_ruta_windows(valor: Optional[str]) -> bool:
    if not valor or not isinstance(valor, str):
        return False
    v = valor.strip()
    if v.startswith("\\\\"):
        return True
    return len(v) >= 2 and v[0].isalpha() and v[1] == ":"
