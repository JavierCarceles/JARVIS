"""
Preflight de aplicaciones para JARVIS.

Actua como politica previa a la apertura, manipulacion y calibracion de una
aplicacion. No abre aplicaciones ni ejecuta acciones de escritorio.

Responsabilidades:
- bloquear aplicaciones conocidas como administrativas/tecnicas;
- resolver, cuando sea posible, el ejecutable real;
- inspeccionar el manifest sin ejecutar el binario;
- detectar requisitos de elevacion o uiAccess;
- exponer disponibilidad, estado de login y recursos conocidos cuando el
  conocimiento de la aplicacion los proporcione;
- devolver una decision estructurada para que CalibrationManager u otros
  planificadores puedan detenerse antes de capturar una interfaz incorrecta.

El modulo no debe asumir que una aplicacion esta autenticada solo porque
puede abrirse. Cuando una aplicacion declara que necesita login y no existe
confirmacion de sesion valida, el resultado queda bloqueado o indeterminado
segun el nivel de informacion disponible.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Set

from src.hands.inventory.system_inventory import es_ruta_almacen_componentes, generate_machine_id
from src.core.log import get_logger

logger = get_logger(__name__)

# Procesos auxiliares (powershell, tasklist...) sin consola visible: una
# consola nueva puede quitar el primer plano a la ventana de la aplicacion.
_SIN_VENTANA = getattr(subprocess, "CREATE_NO_WINDOW", 0)



@dataclass(frozen=True)
class PreflightResult:
    """Resultado estructurado del preflight."""

    allowed: bool
    reason: str
    executable_path: Optional[str] = None
    requires_elevation: bool = False
    confidence: str = "unknown"
    availability: str = "unknown"
    login_required: Optional[bool] = None
    logged_in: Optional[bool] = None
    resources_available: Optional[bool] = None
    blocked_by: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "executable_path": self.executable_path,
            "requires_elevation": self.requires_elevation,
            "confidence": self.confidence,
            "availability": self.availability,
            "login_required": self.login_required,
            "logged_in": self.logged_in,
            "resources_available": self.resources_available,
            "blocked_by": self.blocked_by,
        }


class ApplicationPreflight:
    """
    Analiza una aplicacion antes de que CalibrationManager la abra.

    No ejecuta la aplicacion y no realiza capturas.
    """

    BLOCKED_NAME_PARTS = {
        "application verifier",
        "application_verifier",
        "verifier",
        "administrator",
        "administrador",
        "admin tool",
        "herramienta administrativa",
        "task scheduler",
        "programador de tareas",
        "event viewer",
        "visor de eventos",
        "computer management",
        "administracion de equipos",
        "device manager",
        "administrador de dispositivos",
        "registry editor",
        "editor del registro",
        "local security policy",
        "directiva de seguridad local",
        "hyper v",
        "active directory",
        "windows defender firewall",
        "firewall con seguridad avanzada",
        "services",
        "servicios",
        "iscsi",
    }

    BLOCKED_APP_ID_PARTS = {
        "application_verifier",
        "verifier",
        "task_scheduler",
        "event_viewer",
        "computer_management",
        "device_manager",
        "registry",
        "hyper_v",
        "active_directory",
        "security_policy",
        "firewall",
        "services",
        "administrative",
        "elevated",
    }

    RISKY_EXECUTION_LEVELS = {
        "requireadministrator",
        "highestavailable",
    }

    DEFAULT_RESOURCE_KEYS = (
        "required_resources",
        "resources",
    )

    # Motivos que dicen que el destino no esta en este equipo. Cualquier otro
    # bloqueo deja la disponibilidad como estaba: la aplicacion existe (o no se
    # sabe) y lo que falta es una condicion (login, recursos, permisos).
    UNAVAILABLE_REASONS = frozenset({"executable_not_resolved", "package_not_verified", "bundle_not_found"})

    # Enumerar shell:AppsFolder con ExtendedProperty recorre todas las apps del
    # menu Inicio; en un equipo cargado puede pasar de 10 s y entonces una app
    # instalada (Calculadora por AUMID) se rechazaba como no verificable.
    POWERSHELL_TIMEOUT = 30

    def __init__(self) -> None:
        self._executable_cache: Dict[str, Optional[str]] = {}
        self._manifest_cache: Dict[str, Dict[str, Any]] = {}

    # ======================================================================
    # API PUBLICA
    # ======================================================================

    def check(
        self,
        application: Dict[str, Any],
        ambiguous: bool = False,
    ) -> Dict[str, Any]:
        """
        Analiza una aplicacion sin ejecutarla.

        La informacion de login y recursos puede llegar desde el conocimiento
        de la aplicacion. Este modulo no inventa ese estado.

        Cuando ``ambiguous`` es True, la resolucion de la aplicacion resulto
        ambigua (multiples candidatos dentro del umbral de proximidad) y la
        solicitud se rechaza para no seleccionar silenciosamente una aplicacion
        posiblemente incorrecta (unidad 3.8.3.5).
        """

        blocked = self._policy_gate(application, ambiguous)
        if blocked is not None:
            return blocked

        name = str(application.get("name", "")).strip()
        app_id = str(application.get("app_id", "")).strip()
        login_required = self._optional_bool(application.get("login_required"))
        logged_in = self._optional_bool(application.get("logged_in"))
        resources_available = self._resolve_resources_status(application)

        if sys.platform == "darwin":
            # En macOS no hay PowerShell, shell:AppsFolder ni .exe: el destino es
            # un bundle .app resuelto por el adaptador de lanzamiento macOS.
            return self._check_macos_application(
                application, login_required, logged_in, resources_available
            )

        executable_path = self.resolve_executable(
            name=name,
            app_id=app_id,
        )

        if not executable_path:
            # 3.8.3.5: rechazar rutas inexistentes y destinos no verificables.
            # Una aplicacion solo puede abrirse si se resuelve un ejecutable
            # existente O si tiene un URI de aplicacion valido como destino.
            url = str(application.get("url", "")).strip()
            if url:
                url_validation = self.validate_launch_destination(url)
                if url_validation["valid"]:
                    return self._result(
                        allowed=True,
                        reason=(
                            "No se pudo resolver el ejecutable; se permite URI de "
                            "aplicacion como destino de lanzamiento"
                        ),
                        executable_path=None,
                        requires_elevation=False,
                        confidence="medium",
                        availability="available",
                        login_required=login_required,
                        logged_in=logged_in,
                        resources_available=resources_available,
                    )
            # 3.8.5.1.2: admitir lanzamiento por paquete cuando el app_id
            # procede del descubrimiento y se verifica contra shell:AppsFolder.
            if app_id and self.verify_app_id_in_apps_folder(app_id):
                return self._result(
                    allowed=True,
                    reason=(
                        "No se pudo resolver el ejecutable; se admite "
                        "lanzamiento por paquete (AppX/UWP) verificado en "
                        "shell:AppsFolder"
                    ),
                    executable_path=None,
                    requires_elevation=False,
                    confidence="high",
                    availability="available",
                    login_required=login_required,
                    logged_in=logged_in,
                    resources_available=resources_available,
                    blocked_by=None,
                )

            return self._result(
                allowed=False,
                reason=(
                    "No se pudo resolver el ejecutable y no hay destino de "
                    "lanzamiento verificable"
                ),
                executable_path=None,
                requires_elevation=False,
                confidence="high",
                availability="unknown",
                login_required=login_required,
                logged_in=logged_in,
                resources_available=resources_available,
                blocked_by="executable_not_resolved",
            )

        return self._executable_decision(
            executable_path, login_required, logged_in, resources_available
        )

    def _executable_decision(
        self,
        executable_path: str,
        login_required: Optional[bool],
        logged_in: Optional[bool],
        resources_available: Optional[bool],
    ) -> Dict[str, Any]:
        """Valida un ejecutable resuelto: destino admitido y manifest sin elevacion/uiAccess."""
        # 3.8.3.5: validar que el destino resuelto sea verificable y admisible.
        launch_validation = self.validate_launch_destination(executable_path)
        if not launch_validation["valid"]:
            return self._result(
                allowed=False,
                reason=f"Destino de lanzamiento no verificable: {launch_validation['reason']}",
                executable_path=executable_path,
                requires_elevation=False,
                confidence="high",
                availability="unknown",
                login_required=login_required,
                logged_in=logged_in,
                resources_available=resources_available,
                blocked_by="launch_destination_invalid",
            )

        manifest_info = self.inspect_executable_manifest(executable_path)

        if not manifest_info.get("found"):
            return self._result(
                allowed=True,
                reason="Manifest no disponible o sin nivel de elevaci\u00f3n detectable",
                executable_path=executable_path,
                requires_elevation=False,
                confidence="medium",
                availability="available",
                login_required=login_required,
                logged_in=logged_in,
                resources_available=resources_available,
            )

        requested_level = str(
            manifest_info.get("requested_execution_level", "") or ""
        ).casefold()
        ui_access = bool(manifest_info.get("ui_access", False))

        if requested_level in self.RISKY_EXECUTION_LEVELS:
            return self._result(
                allowed=False,
                reason=f"Manifest solicita requestedExecutionLevel={requested_level}",
                executable_path=executable_path,
                requires_elevation=True,
                confidence="high",
                availability="available",
                login_required=login_required,
                logged_in=logged_in,
                resources_available=resources_available,
                blocked_by="elevation_manifest",
            )

        if ui_access:
            return self._result(
                allowed=False,
                reason="Manifest solicita uiAccess=true",
                executable_path=executable_path,
                requires_elevation=True,
                confidence="high",
                availability="available",
                login_required=login_required,
                logged_in=logged_in,
                resources_available=resources_available,
                blocked_by="ui_access",
            )

        return self._result(
            allowed=True,
            reason="No se detectaron requisitos de elevaci\u00f3n ni bloqueos de preflight",
            executable_path=executable_path,
            requires_elevation=False,
            confidence="high",
            availability="available",
            login_required=login_required,
            logged_in=logged_in,
            resources_available=resources_available,
        )

    def _policy_gate(
        self,
        application: Any,
        ambiguous: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Politica comun previa a resolver el destino.

        Datos validos, nombre no vacio, resolucion no ambigua, nombre/AppID no
        bloqueados, login y recursos. Devuelve el resultado de bloqueo o
        ``None`` si la politica permite continuar. Lo usan ``check`` y
        ``check_launch_target`` para no duplicar la politica.
        """
        if not isinstance(application, dict):
            return self._result(
                allowed=False,
                reason="Datos de aplicaci\u00f3n inv\u00e1lidos",
                confidence="high",
                blocked_by="invalid_application",
                availability="unknown",
            )

        name = str(application.get("name", "")).strip()
        app_id = str(application.get("app_id", "")).strip()

        login_required = self._optional_bool(application.get("login_required"))
        logged_in = self._optional_bool(application.get("logged_in"))
        resources_available = self._resolve_resources_status(application)

        if not name:
            return self._result(
                allowed=False,
                reason="Nombre de aplicaci\u00f3n vac\u00edo",
                confidence="high",
                availability="unknown",
                login_required=login_required,
                logged_in=logged_in,
                resources_available=resources_available,
                blocked_by="invalid_application",
            )

        if ambiguous:
            return self._result(
                allowed=False,
                reason=(
                    "Resoluci\u00f3n de aplicaci\u00f3n ambigua: m\u00faltiples candidatos "
                    "dentro del umbral de proximidad; no se selecciona "
                    "silenciosamente una aplicaci\u00f3n posiblemente incorrecta"
                ),
                confidence="medium",
                availability="unknown",
                login_required=login_required,
                logged_in=logged_in,
                resources_available=resources_available,
                blocked_by="ambiguous_resolution",
            )

        if self._name_is_blocked(name):
            return self._result(
                allowed=False,
                reason="Aplicaci\u00f3n administrativa/t\u00e9cnica no apta para calibraci\u00f3n autom\u00e1tica",
                confidence="high",
                availability="unknown",
                login_required=login_required,
                logged_in=logged_in,
                resources_available=resources_available,
                blocked_by="blocked_name",
            )

        if self._app_id_is_blocked(app_id):
            return self._result(
                allowed=False,
                reason="AppID asociado a una aplicaci\u00f3n administrativa/t\u00e9cnica",
                confidence="high",
                availability="unknown",
                login_required=login_required,
                logged_in=logged_in,
                resources_available=resources_available,
                blocked_by="blocked_app_id",
            )

        if login_required is True and logged_in is False:
            return self._result(
                allowed=False,
                reason="La aplicaci\u00f3n requiere login y no existe una sesi\u00f3n v\u00e1lida",
                confidence="high",
                availability="unknown",
                login_required=True,
                logged_in=False,
                resources_available=resources_available,
                blocked_by="login_required",
            )

        if login_required is True and logged_in is not True:
            return self._result(
                allowed=False,
                reason="La aplicaci\u00f3n requiere login pero el estado de sesi\u00f3n no est\u00e1 confirmado",
                confidence="medium",
                availability="unknown",
                login_required=True,
                logged_in=logged_in,
                resources_available=resources_available,
                blocked_by="login_unknown",
            )

        if resources_available is False:
            return self._result(
                allowed=False,
                reason="No est\u00e1n disponibles todos los recursos requeridos por la aplicaci\u00f3n",
                confidence="high",
                availability="unknown",
                login_required=login_required,
                logged_in=logged_in,
                resources_available=False,
                blocked_by="resources_unavailable",
            )

        return None

    def check_launch_target(
        self,
        application: Dict[str, Any],
        destination: str,
        target_type: Optional[str] = None,
        ambiguous: bool = False,
        mac_boundary: Any = None,
    ) -> Dict[str, Any]:
        """Preflight de un destino YA resuelto en este equipo (no lo lanza).

        Aplica la misma politica que ``check`` (datos, ambiguedad, nombres y
        AppID bloqueados, login, recursos) y despues valida el destino concreto
        segun su tipo, sin volver a resolverlo por nombre:

        * ``exe``: destino admitido + manifest sin elevacion ni uiAccess.
        * ``command``: nombre de comando resuelto por PATH (``shutil.which``) y
          tratado como ``exe``.
        * ``lnk``: acceso directo existente que lleva a un ejecutable, del que
          tambien se inspecciona su manifest; si no se puede saber a que lleva,
          se rechaza.
        * ``aumid``: paquete verificado en ``shell:AppsFolder``.
        * ``uri``/``url``: esquema admitido (``url`` solo http/https).
        * ``bundle`` (macOS): bundle existente, identidad coherente y
          Gatekeeper/cuarentena como motivo de bloqueo (nunca se elude).

        Devuelve el mismo diccionario que ``check``.
        """
        blocked = self._policy_gate(application, ambiguous)
        if blocked is not None:
            return blocked

        login_required = self._optional_bool(application.get("login_required"))
        logged_in = self._optional_bool(application.get("logged_in"))
        resources_available = self._resolve_resources_status(application)
        common = dict(
            login_required=login_required,
            logged_in=logged_in,
            resources_available=resources_available,
        )
        target = str(destination or "").strip()
        ttype = str(target_type or "").strip().lower()
        if not target:
            return self._result(
                allowed=False,
                reason="Destino de lanzamiento vacio",
                confidence="high",
                blocked_by="launch_destination_invalid",
                **common,
            )

        if ttype == "bundle" or (sys.platform == "darwin" and target.casefold().endswith(".app")):
            return self._check_bundle_target(application, target, mac_boundary=mac_boundary, **common)

        if ttype == "aumid":
            if self.verify_app_id_in_apps_folder(target):
                return self._result(
                    allowed=True,
                    reason="Paquete (AppX/UWP) verificado en shell:AppsFolder",
                    confidence="high",
                    availability="available",
                    **common,
                )
            return self._result(
                allowed=False,
                reason="El identificador de paquete no existe en shell:AppsFolder",
                confidence="high",
                blocked_by="package_not_verified",
                **common,
            )

        if ttype == "url":
            scheme = self._uri_scheme(target)
            if scheme not in ("http", "https"):
                return self._result(
                    allowed=False,
                    reason="Solo se admiten URL http/https como destino web",
                    confidence="high",
                    blocked_by="unsupported_uri",
                    **common,
                )

        if ttype == "command":
            resolved = shutil.which(target)
            if not resolved:
                return self._result(
                    allowed=False,
                    reason="El comando no se resuelve en PATH en este equipo",
                    confidence="high",
                    blocked_by="executable_not_resolved",
                    **common,
                )
            target = resolved

        validation = self.validate_launch_destination(target)
        if not validation.get("valid"):
            scheme = self._uri_scheme(target)
            return self._result(
                allowed=False,
                reason="Destino de lanzamiento no verificable: %s" % validation.get("reason", ""),
                confidence="high",
                blocked_by="unsupported_uri" if scheme else "launch_destination_invalid",
                **common,
            )

        launch_type = validation.get("launch_type")
        if launch_type == self.LAUNCH_TYPE_URI:
            return self._result(
                allowed=True,
                reason=str(validation.get("reason", "URI admitida")),
                confidence="high",
                availability="available",
                **common,
            )
        if launch_type == self.LAUNCH_TYPE_SHORTCUT:
            lnk_target = None
            try:
                from src.hands.apps.application_launch_classifier import resolver_target_acceso_directo

                lnk_target = resolver_target_acceso_directo(validation.get("destination") or target)
            except Exception as exc:
                logger.debug("No se pudo resolver el destino del acceso directo: %s", exc)
            if lnk_target:
                return self._executable_decision(lnk_target, login_required, logged_in, resources_available)
            # Un .lnk puede llevar a un .bat, un .ps1 o una consola .msc: si no se
            # puede comprobar que es un programa, no se abre.
            return self._result(
                allowed=False,
                reason="No se pudo comprobar a que programa lleva el acceso directo",
                confidence="medium",
                availability="available",
                blocked_by="launch_destination_invalid",
                **common,
            )
        return self._executable_decision(
            str(validation.get("destination") or target),
            login_required,
            logged_in,
            resources_available,
        )

    def _check_macos_application(
        self,
        application: Dict[str, Any],
        login_required: Optional[bool],
        logged_in: Optional[bool],
        resources_available: Optional[bool],
    ) -> Dict[str, Any]:
        """Rama macOS de ``check``: bundle id/ruta de bundle o URL admitida."""
        common = dict(
            login_required=login_required,
            logged_in=logged_in,
            resources_available=resources_available,
        )
        bundle_path = str(application.get("bundle_path", "") or "").strip()
        bundle_id = str(application.get("bundle_id", "") or "").strip()
        if bundle_path or bundle_id:
            return self._check_bundle_target(application, bundle_path or bundle_id, **common)
        url = str(application.get("url", "") or "").strip()
        executable = str(application.get("executable", "") or "").strip()
        # Con ejecutable propio la URL no basta: Chrome se daba por bueno y se lanzaba
        # el comando "chrome", que en macOS no existe. Hay que buscar su bundle.
        if url and not executable and self.validate_launch_destination(url).get("valid"):
            return self._result(
                allowed=True,
                reason="Se permite URI de aplicacion como destino de lanzamiento",
                confidence="medium",
                availability="available",
                **common,
            )
        return self._result(
            allowed=False,
            reason=(
                "En macOS el destino debe ser un bundle .app resuelto por el "
                "adaptador de lanzamiento (bundle id); no hay ejecutable resuelto"
            ),
            confidence="high",
            availability="unknown",
            blocked_by="executable_not_resolved",
            **common,
        )

    def _check_bundle_target(
        self,
        application: Dict[str, Any],
        bundle: str,
        login_required: Optional[bool] = None,
        logged_in: Optional[bool] = None,
        resources_available: Optional[bool] = None,
        mac_boundary: Any = None,
    ) -> Dict[str, Any]:
        """Valida un bundle macOS y su estado de Gatekeeper/cuarentena.

        ``mac_boundary`` es la frontera nativa del adaptador de lanzamiento
        macOS que resolvio el destino (``MacLaunchBoundary``); si no se da se usa
        la frontera por defecto. Todo acceso al SO pasa por esa frontera.

        No elude Gatekeeper: una app en cuarentena o rechazada por ``spctl``
        queda bloqueada con instrucciones para que el usuario la abra el mismo
        una vez desde Finder.
        """
        common = dict(
            login_required=login_required,
            logged_in=logged_in,
            resources_available=resources_available,
        )
        try:
            from src.hands.apps.launch_macos import inspect_bundle_for_preflight

            info = inspect_bundle_for_preflight(
                bundle,
                expected_bundle_id=str(application.get("bundle_id", "") or "") or None,
                boundary=mac_boundary,
            )
        except Exception as exc:
            logger.warning("No se pudo inspeccionar el bundle macOS: %s", exc)
            return self._result(
                allowed=False,
                reason="No se pudo inspeccionar el bundle: %s" % exc,
                confidence="medium",
                blocked_by="bundle_not_inspectable",
                **common,
            )
        if not info.get("exists"):
            return self._result(
                allowed=False,
                reason="El bundle de la aplicacion no existe en este equipo",
                confidence="high",
                blocked_by="bundle_not_found",
                **common,
            )
        if info.get("identity_mismatch"):
            return self._result(
                allowed=False,
                reason="El bundle id del destino no coincide con la identidad esperada",
                confidence="high",
                blocked_by="bundle_identity_mismatch",
                **common,
            )
        if info.get("quarantined"):
            return self._result(
                allowed=False,
                reason=(
                    "La aplicacion esta en cuarentena de Gatekeeper. JARVIS no la "
                    "abre ni elude la proteccion: abrela tu una vez desde Finder "
                    "(clic derecho > Abrir) y confirma el aviso del sistema"
                ),
                confidence="high",
                availability="available",
                blocked_by="gatekeeper_quarantine",
                **common,
            )
        if info.get("gatekeeper_ok") is False:
            return self._result(
                allowed=False,
                reason=(
                    "Gatekeeper rechaza la aplicacion (spctl --assess). JARVIS no "
                    "elude esta proteccion"
                ),
                confidence="high",
                availability="available",
                blocked_by="gatekeeper_rejected",
                **common,
            )
        return self._result(
            allowed=True,
            reason=(
                "Bundle existente sin cuarentena"
                + ("" if info.get("gatekeeper_ok") else "; evaluacion de Gatekeeper no disponible")
            ),
            executable_path=info.get("executable_path"),
            confidence="high" if info.get("gatekeeper_ok") else "medium",
            availability="available",
            **common,
        )

    def check_application(
        self,
        application: Dict[str, Any],
        ambiguous: bool = False,
    ) -> PreflightResult:
        """Version tipada del chequeo principal."""

        data = self.check(application, ambiguous=ambiguous)
        return PreflightResult(**data)

    def is_safe_to_calibrate(
        self,
        application: Dict[str, Any],
    ) -> bool:
        """Indica si el resultado actual permite iniciar una calibracion."""

        result = self.check(application)
        return bool(result.get("allowed", False))

    def check_login_state(
        self,
        application: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Evalua unicamente el conocimiento explicito de login disponible.

        No intenta detectar visualmente una sesion. La deteccion visual debe
        pertenecer a una capa de conocimiento/percepcion especifica de la
        aplicacion.
        """

        login_required = (
            self._optional_bool(application.get("login_required"))
            if isinstance(application, dict)
            else None
        )

        logged_in = (
            self._optional_bool(application.get("logged_in"))
            if isinstance(application, dict)
            else None
        )

        if login_required is True:
            if logged_in is True:
                return {
                    "status": "authenticated",
                    "login_required": True,
                    "logged_in": True,
                    "allowed": True,
                }

            if logged_in is False:
                return {
                    "status": "not_authenticated",
                    "login_required": True,
                    "logged_in": False,
                    "allowed": False,
                }

            return {
                "status": "unknown",
                "login_required": True,
                "logged_in": None,
                "allowed": False,
            }

        if login_required is False:
            return {
                "status": "not_required",
                "login_required": False,
                "logged_in": logged_in,
                "allowed": True,
            }

        return {
            "status": "unknown",
            "login_required": None,
            "logged_in": logged_in,
            "allowed": True,
        }

    def check_resources(
        self,
        application: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Evalua recursos explicitamente conocidos por la aplicacion."""

        status = self._resolve_resources_status(application)

        if status is True:
            return {
                "status": "available",
                "available": True,
            }

        if status is False:
            return {
                "status": "unavailable",
                "available": False,
            }

        return {
            "status": "unknown",
            "available": None,
        }

    # ======================================================================
    # NOMBRES
    # ======================================================================

    def is_administrative_name(self, name: str) -> bool:
        """True si el nombre es de una herramienta administrativa o tecnica sobre la que no se actua."""
        return bool(str(name or "").strip()) and self._name_is_blocked(name)

    def _name_is_blocked(self, name: str) -> bool:
        normalized = self._normalize(name)
        if not normalized:
            return True

        return any(
            normalized_blocked in normalized
            for normalized_blocked in self._normalized_values(self.BLOCKED_NAME_PARTS)
            if normalized_blocked
        )

    def _app_id_is_blocked(self, app_id: str) -> bool:
        normalized = self._normalize(app_id)
        if not normalized:
            return False

        return any(
            normalized_blocked in normalized
            for normalized_blocked in self._normalized_values(self.BLOCKED_APP_ID_PARTS)
            if normalized_blocked
        )

    # ======================================================================
    # RECURSOS / ESTADO CONOCIDO
    # ======================================================================

    def _resolve_resources_status(
        self,
        application: Dict[str, Any],
    ) -> Optional[bool]:
        if not isinstance(application, dict):
            return None

        explicit = application.get("resources_available")
        explicit_bool = self._optional_bool(explicit)
        if explicit_bool is not None:
            return explicit_bool

        resources = None
        for key in self.DEFAULT_RESOURCE_KEYS:
            if key in application:
                resources = application.get(key)
                break

        if resources is None:
            return None

        if isinstance(resources, bool):
            return resources

        if isinstance(resources, dict):
            values = resources.values()
            statuses = [self._optional_bool(value) for value in values]
            normalized = [value for value in statuses if value is not None]
            if not normalized:
                return None
            return all(normalized)

        if isinstance(resources, (list, tuple, set)):
            if not resources:
                return True
            statuses = [self._optional_bool(value) for value in resources]
            normalized = [value for value in statuses if value is not None]
            if not normalized:
                return None
            return all(normalized)

        return self._optional_bool(resources)

    @staticmethod
    def _optional_bool(value: Any) -> Optional[bool]:
        if isinstance(value, bool):
            return value

        if value is None:
            return None

        if isinstance(value, str):
            normalized = value.strip().casefold()
            if normalized in {"true", "1", "yes", "si", "s\u00ed", "available", "ok"}:
                return True
            if normalized in {"false", "0", "no", "unavailable", "disabled"}:
                return False

        return None

    # ======================================================================
    # RESOLUCION DEL EJECUTABLE
    # ======================================================================

    def resolve_executable(
        self,
        name: str,
        app_id: str,
    ) -> Optional[str]:
        cache_key = f"{name.casefold()}|{app_id.casefold()}"

        if cache_key in self._executable_cache:
            return self._executable_cache[cache_key]

        executable = None

        # 1) Resolver via shell:AppsFolder (menu de inicio / UWP).
        try:
            executable = self._resolve_from_apps_folder(
                name=name,
                app_id=app_id,
            )
        except Exception:
            executable = None

        if executable:
            executable = os.path.abspath(executable)
            if not os.path.isfile(executable):
                executable = None

        # 2) Fallback al inventario local cuando shell:AppsFolder no resuelve.
        #    El inventario ya sabe donde esta el ejecutable en disco aunque
        #    no este en shell:AppsFolder como ruta .exe verificable.
        if not executable:
            try:
                executable = self._resolve_from_inventory_local(
                    name=name,
                    app_id=app_id,
                )
            except Exception:
                executable = None

        if executable:
            executable = os.path.abspath(executable)
            if not os.path.isfile(executable):
                executable = None

        # 3) Fallback directo a PATH y App Paths del registro cuando
        #    shell:AppsFolder y el inventario no resuelven. Permite abrir
        #    instancias propias por la ruta de produccion (p. ej.
        #    notepad.exe en system32) sin previo registro en el catalogo ni
        #    en el inventario local. No hace recorrido recursivo del disco.
        if not executable and sys.platform == "win32":
            try:
                import shutil as _shutil

                candidato = _shutil.which(name + ".exe") or _shutil.which(name)
                if candidato and os.path.isfile(candidato):
                    executable = os.path.abspath(candidato)
            except Exception:
                executable = None
            if not executable:
                executable = self._resolve_from_app_paths(name)

        if executable:
            executable = os.path.abspath(executable)
            if not os.path.isfile(executable):
                executable = None

        self._executable_cache[cache_key] = executable
        return executable

    @staticmethod
    def _resolve_from_app_paths(name: str) -> Optional[str]:
        """Resuelve `name` por la clave App Paths del registro (HKCU y HKLM).

        Es el mismo registro que usa Windows para abrir un programa por nombre
        (Win+R ``chrome``): un navegador o aplicacion instalada fuera de PATH
        (``C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe``) queda
        localizable sin recorrer el disco. Solo lectura del registro.
        """
        if sys.platform != "win32" or not name:
            return None
        clave = name if name.casefold().endswith(".exe") else name + ".exe"
        if any(sep in clave for sep in ("\\", "/")):
            return None
        try:
            import winreg  # type: ignore
        except ImportError:
            return None
        raiz = "Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\" + clave
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, raiz) as key:
                    valor, _tipo = winreg.QueryValueEx(key, "")
            except OSError:
                continue
            ruta = os.path.expandvars(str(valor or "").strip().strip('"'))
            if ruta and os.path.isfile(ruta) and ruta.casefold().endswith(".exe"):
                return os.path.abspath(ruta)
        return None

    def _resolve_from_inventory_local(
        self,
        name: str,
        app_id: Optional[str] = None,
    ) -> Optional[str]:
        """
        Resuelve el ejecutable consultando la base de inventario local
        (data/system_inventory.sqlite3) cuando shell:AppsFolder no devuelve
        una ruta verificable.

        Es un fallback general para cualquier falso negativo de shell:AppsFolder:
        busca en el inventario local una entrada de tipo file, extension .exe,
        no excluida, en volumen montado, cuya ruta exista en disco real.
        Respeta el aislamiento por machine_id.

        Se prueban las variantes de nombre: el name tal cual y, si termina en
        .exe, tambien sin la extension (por si el inventario lo guarda sin ella).

        Si app_id es una ruta absoluta de un .exe existente en disco y esa ruta
        aparece en el inventario local, se devuelve directamente.
        """
        from src.hands.inventory.system_inventory_storage import SystemInventoryStorage

        repo_root = Path(__file__).resolve().parents[3]
        db_path = repo_root / "data" / "system_inventory.sqlite3"
        storage = SystemInventoryStorage(db_path)
        try:
            machine_id = generate_machine_id()

            # Variantes de nombre a probar en el inventario.
            nombres_a_probar = {name}
            if name.casefold().endswith(".exe"):
                nombres_a_probar.add(name[:-4])
            else:
                # El inventario guarda el nombre real del fichero
                # ("notepad.exe") y la busqueda por nombre es exacta.
                nombres_a_probar.add(name + ".exe")

            for nombre in nombres_a_probar:
                resultados = storage.search(
                    machine_id=machine_id,
                    name=nombre,
                    extension=".exe",
                    tipo="file",
                    disponible=True,
                    solo_volumes_montados=True,
                    limit=20,
                )
                for entrada in resultados:
                    ruta = entrada.get("absolute_path")
                    if (
                        ruta
                        and not es_ruta_almacen_componentes(ruta)
                        and os.path.isfile(ruta)
                        and ruta.casefold().endswith(".exe")
                    ):
                        return os.path.abspath(ruta)

            # Si app_id es una ruta absoluta de un .exe en disco, verificar que
            # exista en el inventario local antes de devolverla.
            if app_id and os.path.isfile(app_id) and app_id.casefold().endswith(".exe"):
                resultados = storage.search(
                    machine_id=machine_id,
                    # El nombre acota por su indice; solo por la ruta se recorren millones de filas.
                    name=os.path.basename(app_id),
                    ruta=app_id,
                    tipo="file",
                    disponible=True,
                    solo_volumes_montados=True,
                    limit=5,
                )
                app_id_norm = os.path.normcase(app_id)
                for entrada in resultados:
                    ruta = entrada.get("absolute_path")
                    if ruta and os.path.normcase(ruta) == app_id_norm:
                        return os.path.abspath(ruta)
        finally:
            storage.close()
        return None

    def _resolve_from_apps_folder(
        self,
        name: str,
        app_id: str,
    ) -> Optional[str]:
        # Sin fijar la salida, la ruta de un usuario con tilde en el nombre llegaba rota y no se encontraba.
        script = r"""
$ErrorActionPreference = "SilentlyContinue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$shell = New-Object -ComObject Shell.Application
$folder = $shell.Namespace("shell:AppsFolder")

if ($null -eq $folder) {
    exit 0
}

$items = $folder.Items()

foreach ($item in $items) {
    $itemName = [string]$item.Name
    $aumid = [string]$item.ExtendedProperty("System.AppUserModel.ID")
    $target = [string]$item.ExtendedProperty("System.Link.TargetParsingPath")
    $itemPath = [string]$item.Path

    $matched = $false

    if ($env:JARVIS_APP_ID) {
        if ($aumid -and ($aumid -ieq $env:JARVIS_APP_ID)) {
            $matched = $true
        }

        if ($itemPath -and ($itemPath -ieq $env:JARVIS_APP_ID)) {
            $matched = $true
        }
    }

    if (-not $matched -and $env:JARVIS_APP_NAME) {
        if ($itemName -ieq $env:JARVIS_APP_NAME) {
            $matched = $true
        }
    }

    if ($matched) {
        [pscustomobject]@{
            Name = $itemName
            AppUserModelId = $aumid
            Target = $target
            Path = $itemPath
        } | ConvertTo-Json -Compress

        exit 0
    }
}
"""

        env = os.environ.copy()
        env["JARVIS_APP_NAME"] = str(name)
        env["JARVIS_APP_ID"] = str(app_id)

        try:
            process = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    script,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.POWERSHELL_TIMEOUT,
                env=env,
                creationflags=_SIN_VENTANA,
            )

            if process.returncode != 0:
                return None

            output = process.stdout.strip().lstrip("\ufeff")
            if not output:
                return None

            data = json.loads(output)
            if not isinstance(data, dict):
                return None

            target = str(data.get("Target", "") or "").strip()
            if target and self._is_executable(target):
                return target

            item_path = str(data.get("Path", "") or "").strip()
            if item_path and self._is_executable(item_path):
                return item_path

            return self._resolve_from_target_string(target)

        except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError):
            return None
        except Exception:
            return None

    def verify_app_id_in_apps_folder(self, app_id: str) -> bool:
        """
        Verifica que un app_id exista realmente en shell:AppsFolder.

        No construye comandos de lanzamiento ni aplica heuristicas sobre
        cadenas arbitrarias: solo confirma la existencia del app_id en el
        catalogo de aplicaciones instaladas del sistema (origen de
        descubrimiento). Retorna False ante cualquier error de entorno.
        """

        if not app_id or not isinstance(app_id, str):
            return False

        script = r"""
$ErrorActionPreference = "SilentlyContinue"

$shell = New-Object -ComObject Shell.Application
$folder = $shell.Namespace("shell:AppsFolder")

if ($null -eq $folder) {
    exit 1
}

$items = $folder.Items()
$found = $false

foreach ($item in $items) {
    $aumid = [string]$item.ExtendedProperty("System.AppUserModel.ID")
    $itemPath = [string]$item.Path

    if ($aumid -and ($aumid -ieq $env:JARVIS_APP_ID)) {
        $found = $true
        break
    }

    if ($itemPath -and ($itemPath -ieq $env:JARVIS_APP_ID)) {
        $found = $true
        break
    }
}

if ($found) { exit 0 } else { exit 1 }
"""

        env = os.environ.copy()
        env["JARVIS_APP_ID"] = str(app_id)

        try:
            process = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    script,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.POWERSHELL_TIMEOUT,
                env=env,
                creationflags=_SIN_VENTANA,
            )
            return process.returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            return False
        except Exception:
            return False

    @staticmethod
    def _resolve_from_target_string(target: str) -> Optional[str]:
        if not target:
            return None

        target = target.strip().strip('"')
        return target if ApplicationPreflight._is_executable(target) else None

    @staticmethod
    def _is_executable(path: str) -> bool:
        if not path:
            return False

        try:
            resolved = os.path.abspath(path)
            return os.path.isfile(resolved) and resolved.casefold().endswith(".exe")
        except Exception:
            return False

    # ======================================================================
    # VALIDACION DE DESTINO DE LANZAMIENTO (3.8.3.3)
    # ======================================================================

    LAUNCH_TYPE_EXECUTABLE = "ejecutable"
    LAUNCH_TYPE_SHORTCUT = "acceso_directo"
    LAUNCH_TYPE_URI = "uri_aplicacion"
    LAUNCH_TYPE_PACKAGE = "paquete"
    LAUNCH_TYPE_BUNDLE = "bundle"
    LAUNCH_TYPE_LAUNCHER = "lanzador"

    # Esquemas de URI de aplicacion reconocidos como destino de lanzamiento
    # admitido. No requieren archivo en disco. El tipo "paquete" se admite
    # cuando el app_id procede del descubrimiento y se verifica contra
    # shell:AppsFolder (unidad 3.8.5.1.2); no se inventan mecanismos de
    # lanzamiento sobre cadenas arbitrarias.
    _URI_SCHEMES = (
        "ms-settings",
        "microsoft-edge",
        "ms-store",
        "ms-windows-store",
        "mailto",
        "http",
        "https",
    )

    @staticmethod
    def _is_windows_path(destination: str) -> bool:
        """True si destination parece una ruta de archivo de Windows (unidad o UNC)."""
        if not destination or not isinstance(destination, str):
            return False
        d = destination.strip()
        if d.startswith("\\\\"):
            return True
        return len(d) >= 2 and d[0].isalpha() and d[1] == ":"

    @staticmethod
    def _uri_scheme(destination: str) -> Optional[str]:
        """Devuelve el esquema de URI si destination tiene uno valido y no es ruta de Windows."""
        if not destination or not isinstance(destination, str):
            return None
        if ApplicationPreflight._is_windows_path(destination):
            return None
        match = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):", destination.strip())
        return match.group(1).lower() if match else None

    def validate_launch_destination(
        self,
        destination: str,
    ) -> Dict[str, Any]:
        """
        Valida que un destino de lanzamiento exista y corresponda a un tipo
        de lanzamiento admitido.

        No lanza la aplicacion ni abre nada; solo valida estaticamente el
        destino resuelto (por ejemplo, el devuelto por resolve_executable).

        Retorna un dict con:
          - valid: bool, si el destino es admisible para lanzamiento.
          - launch_type: Optional[str], tipo clasificado o None.
          - destination: str, destino normalizado/absoluto cuando aplica.
          - reason: str, motivo legible del resultado.
        """
        if not destination or not isinstance(destination, str):
            return {
                "valid": False,
                "launch_type": None,
                "destination": destination,
                "reason": "Destino vac\u00edo o no es una cadena",
            }

        destination = destination.strip()
        if not destination:
            return {
                "valid": False,
                "launch_type": None,
                "destination": "",
                "reason": "Destino vac\u00edo tras normalizar",
            }

        # 1) URI de aplicacion: esquema URI valido (no requiere archivo en disco).
        scheme = self._uri_scheme(destination)
        if scheme:
            if scheme in self._URI_SCHEMES:
                return {
                    "valid": True,
                    "launch_type": self.LAUNCH_TYPE_URI,
                    "destination": destination,
                    "reason": f"URI de aplicaci\u00f3n admitida (esquema {scheme})",
                }
            return {
                "valid": False,
                "launch_type": None,
                "destination": destination,
                "reason": f"Esquema de URI no admitido como lanzamiento: {scheme}",
            }

        # 2) Ruta de archivo: normalizar a absoluta y comprobar existencia.
        try:
            resolved = os.path.abspath(destination)
        except Exception:
            return {
                "valid": False,
                "launch_type": None,
                "destination": destination,
                "reason": "No se pudo normalizar la ruta del destino",
            }

        if not os.path.exists(resolved):
            return {
                "valid": False,
                "launch_type": None,
                "destination": resolved,
                "reason": "El destino no existe",
            }

        if (
            sys.platform == "darwin"
            and resolved.casefold().endswith(".app")
            and os.path.isdir(resolved)
            and os.path.isfile(os.path.join(resolved, "Contents", "Info.plist"))
        ):
            return {
                "valid": True,
                "launch_type": self.LAUNCH_TYPE_BUNDLE,
                "destination": resolved,
                "reason": "Bundle de aplicacion macOS existente admitido",
            }

        if os.path.isdir(resolved):
            return {
                "valid": False,
                "launch_type": None,
                "destination": resolved,
                "reason": "El destino es un directorio, no un lanzamiento",
            }

        if resolved.casefold().endswith(".lnk"):
            return {
                "valid": True,
                "launch_type": self.LAUNCH_TYPE_SHORTCUT,
                "destination": resolved,
                "reason": "Acceso directo existente admitido",
            }

        if self._is_executable(resolved):
            return {
                "valid": True,
                "launch_type": self.LAUNCH_TYPE_EXECUTABLE,
                "destination": resolved,
                "reason": "Ejecutable existente admitido",
            }

        return {
            "valid": False,
            "launch_type": None,
            "destination": resolved,
            "reason": "Tipo de archivo no admitido como lanzamiento",
        }

    # ======================================================================
    # MANIFEST
    # ======================================================================

    def inspect_executable_manifest(
        self,
        executable_path: str,
    ) -> Dict[str, Any]:
        normalized_path = os.path.abspath(executable_path)
        cache_key = normalized_path.casefold()

        cached = self._manifest_cache.get(cache_key)
        if cached is not None:
            return dict(cached)

        result = {
            "found": False,
            "requested_execution_level": None,
            "ui_access": False,
            "source": None,
        }

        sidecar_manifest = Path(normalized_path + ".manifest")
        if sidecar_manifest.exists():
            parsed = self._parse_manifest_file(sidecar_manifest)
            if parsed:
                result.update(parsed)
                result["source"] = str(sidecar_manifest)
                self._manifest_cache[cache_key] = dict(result)
                return dict(result)

        embedded_manifest = self._extract_embedded_manifest(normalized_path)
        if embedded_manifest:
            parsed = self._parse_manifest_xml(embedded_manifest)
            if parsed:
                result.update(parsed)
                result["source"] = normalized_path

        self._manifest_cache[cache_key] = dict(result)
        return dict(result)

    def _parse_manifest_file(self, path: Path) -> Dict[str, Any]:
        try:
            return self._parse_manifest_xml(path.read_bytes())
        except Exception:
            return {}

    def _parse_manifest_xml(self, raw: Any) -> Dict[str, Any]:
        if not raw:
            return {}

        try:
            if isinstance(raw, bytes):
                xml_text = None

                for encoding in ("utf-8", "utf-16", "utf-16-le", "utf-16-be"):
                    try:
                        candidate = raw.decode(encoding)
                    except UnicodeDecodeError:
                        continue

                    if (
                        "<assembly" in candidate
                        or "<asmv3:requestedExecutionLevel" in candidate
                    ):
                        xml_text = candidate
                        break

                if xml_text is None:
                    xml_text = raw.decode("utf-8", errors="ignore")
            else:
                xml_text = str(raw)

            root = ET.fromstring(xml_text)

            requested_level = None
            ui_access = False

            for element in root.iter():
                local_name = element.tag.split("}")[-1].casefold()

                if local_name == "requestedexecutionlevel":
                    requested_level = element.attrib.get("level")

                    ui_value = element.attrib.get("uiAccess")
                    if ui_value is None:
                        ui_value = element.attrib.get("uiaccess")

                    if ui_value:
                        ui_access = ui_value.casefold() == "true"

            return {
                "found": True,
                "requested_execution_level": requested_level,
                "ui_access": ui_access,
            }

        except (ET.ParseError, ValueError, TypeError):
            return {}

    # ======================================================================
    # EXTRACCION DE MANIFEST EMBEBIDO
    # ======================================================================

    def _extract_embedded_manifest(
        self,
        executable_path: str,
    ) -> Optional[bytes]:
        """Extrae RT_MANIFEST del PE sin ejecutar el binario."""

        try:
            import pefile
        except ImportError:
            return None

        pe = None

        try:
            pe = pefile.PE(executable_path, fast_load=False)

            if not hasattr(pe, "DIRECTORY_ENTRY_RESOURCE"):
                return None

            manifest_type_id = 24

            for resource_type in pe.DIRECTORY_ENTRY_RESOURCE.entries:
                if resource_type.id != manifest_type_id or not hasattr(
                    resource_type, "directory"
                ):
                    continue

                for resource_id in resource_type.directory.entries:
                    if not hasattr(resource_id, "directory"):
                        continue

                    for resource_lang in resource_id.directory.entries:
                        if not hasattr(resource_lang, "data"):
                            continue

                        data_entry = resource_lang.data
                        offset = int(data_entry.struct.OffsetToData)
                        size = int(data_entry.struct.Size)

                        return pe.get_data(offset, size)

        except Exception:
            return None
        finally:
            try:
                if pe is not None:
                    pe.close()
            except Exception:
                pass

        return None

    # ======================================================================
    # RESULTADO
    # ======================================================================

    @staticmethod
    def _result(
        allowed: bool,
        reason: str,
        executable_path: Optional[str] = None,
        requires_elevation: bool = False,
        confidence: str = "unknown",
        availability: str = "unknown",
        login_required: Optional[bool] = None,
        logged_in: Optional[bool] = None,
        resources_available: Optional[bool] = None,
        blocked_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        if blocked_by in ApplicationPreflight.UNAVAILABLE_REASONS and str(availability) == "unknown":
            availability = "unavailable"
        return PreflightResult(
            allowed=bool(allowed),
            reason=str(reason),
            executable_path=executable_path,
            requires_elevation=bool(requires_elevation),
            confidence=str(confidence),
            availability=str(availability),
            login_required=login_required,
            logged_in=logged_in,
            resources_available=resources_available,
            blocked_by=blocked_by,
        ).to_dict()

    # ======================================================================
    # CACHE / UTILIDADES
    # ======================================================================

    def clear_cache(self) -> None:
        """Limpia resultados de resolucion y manifest."""

        self._executable_cache.clear()
        self._manifest_cache.clear()

    @staticmethod
    def _normalized_values(values: Iterable[str]) -> Set[str]:
        return {ApplicationPreflight._normalize(value) for value in values if value}

    @staticmethod
    def _normalize(value: str) -> str:
        if not value:
            return ""

        normalized = unicodedata.normalize("NFKD", str(value))
        normalized = normalized.encode("ascii", "ignore").decode("ascii")
        normalized = normalized.casefold()
        normalized = re.sub(r"[^a-z0-9]+", "_", normalized)
        return normalized.strip("_")


# ============================================================================
# SINGLETON
# ============================================================================


_application_preflight: Optional[ApplicationPreflight] = None


def get_application_preflight() -> ApplicationPreflight:
    global _application_preflight

    if _application_preflight is None:
        _application_preflight = ApplicationPreflight()

    return _application_preflight
