# -*- coding: ascii -*-
"""
Instancia aislada de VS Code para el asistente, con el escritorio doblado (19.13, 19.14, 19.17).

No se abre VS Code ni se teclea nada: el escritorio, el lanzador de procesos y
el teclado son dobles. Se comprueba la auditoria de la extension (falla
cerrado), que el perfil solo se escribe en su carpeta, que la instancia se
lanza aislada y sin la clave del proveedor, que la ventana elegida es la
nueva, que nunca se teclea si la ventana del ciclo no tiene el foco y que solo
se cierra esa ventana. El comportamiento real queda por validar.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from src.automejora import asistente
from src.automejora.asistente import VSCodeAssistant
from src.desktop import monitor_topology
from src.desktop.platform_contract import PlatformErrorCode, PlatformResult, WindowInfo
from src.hands.input import keyboard

EXTENSION = "supercomplete.vscode-supercomplete"
PERSONAL, NUEVA = 10, 20
MONITOR_PRUEBAS = "pantalla-2"


def _instalar(carpeta: Path, version: str = "1.2.3", contenido: str = "codigo") -> Path:
    extension = carpeta / f"{EXTENSION}-{version}"
    extension.mkdir(parents=True)
    (extension / "package.json").write_text(json.dumps({"name": "vscode-supercomplete", "version": version}),
                                            encoding="utf-8")
    (extension / "main.js").write_text(contenido, encoding="utf-8")
    return extension


def _ajustes(version: str = "", huella: str = "", comando: str = "supercomplete.nuevoChat") -> Dict[str, Any]:
    return {"asistente": {"extension": EXTENSION, "version": version, "sha256": huella, "comando_chat_nuevo": comando}}


class _Escritorio:
    """Escritorio con la ventana personal de VS Code; la del ciclo aparece al lanzar la instancia."""

    def __init__(self) -> None:
        self.ventanas: Dict[int, WindowInfo] = {
            PERSONAL: WindowInfo(window_id=PERSONAL, pid=1, title="proyecto - Visual Studio Code",
                                 is_visible=True, display_id="pantalla-1"),
        }
        self.en_frente: Optional[int] = PERSONAL
        self.pedidos: List[Any] = []
        self.activa_de_verdad = True

    def aparece(self, titulo: str) -> None:
        self.ventanas[NUEVA] = WindowInfo(window_id=NUEVA, pid=2, title=titulo, is_visible=True,
                                          display_id="pantalla-1")

    def list_windows(self, pid: Any = None, visible_only: bool = True) -> PlatformResult:
        del pid, visible_only
        return PlatformResult.success(list(self.ventanas.values()))

    def get_window(self, window_id: int) -> PlatformResult:
        ventana = self.ventanas.get(int(window_id))
        if ventana is None:
            return PlatformResult.failure(PlatformErrorCode.NOT_FOUND, "no existe")
        return PlatformResult.success(ventana)

    def move_window_to_display(self, window_id: int, display_id: str) -> PlatformResult:
        self.pedidos.append(("mover", int(window_id), display_id))
        self.ventanas[int(window_id)].display_id = display_id
        return PlatformResult.success(self.ventanas[int(window_id)])

    def maximize_window(self, window_id: int) -> PlatformResult:
        self.pedidos.append(("maximizar", int(window_id)))
        return PlatformResult.success(self.ventanas[int(window_id)])

    def activate_window(self, window_id: int) -> PlatformResult:
        self.pedidos.append(("activar", int(window_id)))
        if self.activa_de_verdad:
            self.en_frente = int(window_id)
        return PlatformResult.success(self.ventanas.get(int(window_id)))

    def is_foreground(self, window_id: int) -> bool:
        return self.en_frente == int(window_id)

    def close_window(self, window_id: int) -> PlatformResult:
        self.pedidos.append(("cerrar", int(window_id)))
        self.ventanas.pop(int(window_id), None)
        return PlatformResult.success(None)


class _Teclado:
    """Teclado doble: anota lo que se le pide y con que ventana."""

    def __init__(self) -> None:
        self.pulsado: List[Any] = []

    def execute_hotkey(self, combo: Any = None, hold_time: float = 0.1, window_id: Any = None) -> bool:
        del hold_time
        self.pulsado.append(("acorde", tuple(combo), window_id))
        return True

    def type_text(self, text: str, window_id: Any = None) -> bool:
        self.pulsado.append(("texto", text, window_id))
        return True

    def press_key(self, key: str, hold_time: float = 0.1, window_id: Any = None) -> bool:
        del hold_time
        self.pulsado.append(("tecla", key, window_id))
        return True


@pytest.fixture
def montaje(tmp_path, monkeypatch):
    """Asistente con escritorio, lanzador y teclado dobles; la ventana aparece cuando se lanza."""
    escritorio, teclado = _Escritorio(), _Teclado()
    lanzados: List[Any] = []
    copia = tmp_path / "jarvis_mejora_op1"
    copia.mkdir()

    def lanzar(argv: Any, entorno: Dict[str, str]) -> Any:
        lanzados.append((list(argv), dict(entorno)))
        escritorio.aparece(f"{copia.name} - Visual Studio Code")
        return SimpleNamespace(pid=2)

    for nombre in ("execute_hotkey", "type_text", "press_key"):
        monkeypatch.setattr(keyboard, nombre, getattr(teclado, nombre))
    monkeypatch.setattr(monitor_topology, "get_current_topology", lambda adaptador=None: "topologia")
    monkeypatch.setattr(
        monitor_topology.TestMonitorPolicy, "select",
        lambda self, topologia: SimpleNamespace(display=SimpleNamespace(display_id=MONITOR_PRUEBAS), reason=""),
    )
    monkeypatch.setenv("OPENAI_API_KEY", "sk-no-debe-heredarse")
    reloj = iter(range(10000))
    instancia = VSCodeAssistant(
        tmp_path / "datos", _ajustes(), desktop=escritorio, spawner=lanzar,
        which=lambda nombre: "/usr/bin/code", sleep=lambda segundos: None, clock=lambda: float(next(reloj)),
    )
    return SimpleNamespace(asistente=instancia, escritorio=escritorio, teclado=teclado, lanzados=lanzados,
                           copia=copia, datos=tmp_path / "datos")


# ---------------------------------------------------------------------------
# Auditoria de la extension: falla cerrado
# ---------------------------------------------------------------------------


def test_la_huella_es_estable_y_cambia_con_un_solo_byte(tmp_path):
    _instalar(tmp_path / "a")
    _instalar(tmp_path / "b")
    _instalar(tmp_path / "c", contenido="codigO")

    huella_a = asistente.extension_fingerprint(tmp_path / "a", EXTENSION)
    huella_b = asistente.extension_fingerprint(tmp_path / "b", EXTENSION)
    huella_c = asistente.extension_fingerprint(tmp_path / "c", EXTENSION)

    assert huella_a == huella_b
    assert huella_a is not None and huella_c is not None
    assert huella_a[0] == "1.2.3" and len(huella_a[1]) == 64
    assert huella_a[1] != huella_c[1]
    assert asistente.extension_fingerprint(tmp_path / "vacia", EXTENSION) is None


def test_la_extension_auditada_pasa_y_cualquier_otra_cosa_no(tmp_path):
    carpeta = tmp_path / "extensiones"
    _instalar(carpeta)
    version, huella = asistente.extension_fingerprint(carpeta, EXTENSION) or ("", "")

    assert asistente.audit_extension(carpeta, _ajustes(version, huella)) is None
    sin_auditar = asistente.audit_extension(carpeta, _ajustes())
    assert sin_auditar is not None and "no esta auditado" in sin_auditar
    assert version in sin_auditar and huella in sin_auditar  # el dueno la revisa y la fija
    otra_version = asistente.audit_extension(carpeta, _ajustes("9.9.9", huella))
    assert otra_version is not None and "no es la auditada" in otra_version
    otra_huella = asistente.audit_extension(carpeta, _ajustes(version, "0" * 64))
    assert otra_huella is not None and "no es la auditada" in otra_huella
    assert "no esta instalada" in str(asistente.audit_extension(tmp_path / "otra", _ajustes(version, huella)))
    assert asistente.audit_extension(carpeta, _ajustes(version, huella, comando="")) is not None
    assert asistente.audit_extension(carpeta, {}) is not None


def test_con_otra_extension_al_lado_no_se_abre(tmp_path):
    """VS Code las cargaria todas, y solo se ha revisado una."""
    carpeta = tmp_path / "extensiones"
    _instalar(carpeta)
    version, huella = asistente.extension_fingerprint(carpeta, EXTENSION) or ("", "")
    (carpeta / ".a1b2c3").mkdir()  # restos de una instalacion: VS Code no los mira
    assert asistente.audit_extension(carpeta, _ajustes(version, huella)) is None

    (carpeta / "otra.extension-1.0.0").mkdir()

    motivo = asistente.audit_extension(carpeta, _ajustes(version, huella))
    assert motivo is not None and "otra.extension-1.0.0" in motivo


def test_los_ajustes_que_el_dueno_puso_en_el_perfil_se_conservan(tmp_path):
    usuario = tmp_path / "perfil" / "User"
    usuario.mkdir(parents=True)
    (usuario / "settings.json").write_text('{"supercomplete.modelo": "x", "update.mode": "default"}', encoding="utf-8")
    (usuario / "keybindings.json").write_text('[{"key": "f5", "command": "otro"}]', encoding="utf-8")

    asistente.write_profile(tmp_path / "perfil", "supercomplete.nuevoChat")
    asistente.write_profile(tmp_path / "perfil", "supercomplete.nuevoChat")

    ajustes = json.loads((usuario / "settings.json").read_text(encoding="utf-8"))
    assert (ajustes["supercomplete.modelo"], ajustes["update.mode"]) == ("x", "none")
    atajos = json.loads((usuario / "keybindings.json").read_text(encoding="utf-8"))
    assert [atajo["command"] for atajo in atajos] == ["otro", "supercomplete.nuevoChat"]


def test_el_perfil_solo_se_escribe_en_su_carpeta(tmp_path):
    perfil = tmp_path / "perfil"

    asistente.write_profile(perfil, "supercomplete.nuevoChat")

    escritos = sorted(str(ruta.relative_to(tmp_path)).replace("\\", "/") for ruta in tmp_path.rglob("*") if ruta.is_file())
    assert escritos == ["perfil/User/keybindings.json", "perfil/User/settings.json"]
    ajustes = json.loads((perfil / "User" / "settings.json").read_text(encoding="utf-8"))
    assert ajustes["extensions.autoUpdate"] is False
    assert ajustes["telemetry.telemetryLevel"] == "off"
    atajos = json.loads((perfil / "User" / "keybindings.json").read_text(encoding="utf-8"))
    assert atajos == [{"key": "ctrl+alt+shift+j", "command": "supercomplete.nuevoChat"}]


# ---------------------------------------------------------------------------
# Abrir
# ---------------------------------------------------------------------------


def test_se_lanza_aislada_sin_la_clave_y_se_elige_la_ventana_nueva(montaje):
    assert montaje.asistente.open(montaje.copia) is None

    argv, entorno = montaje.lanzados[0]
    assert argv == [
        "/usr/bin/code", "--user-data-dir", str(montaje.datos / "vscode_perfil"),
        "--extensions-dir", str(montaje.datos / "vscode_extensiones"), "--new-window", str(montaje.copia),
    ]
    assert "OPENAI_API_KEY" not in entorno
    assert montaje.asistente.window_id == NUEVA  # nunca la personal, aunque tambien sea de VS Code
    assert montaje.escritorio.pedidos == [("mover", NUEVA, MONITOR_PRUEBAS), ("maximizar", NUEVA)]
    assert montaje.asistente.alive() is True


def test_sin_el_comando_code_no_se_lanza_nada(montaje):
    montaje.asistente._which = lambda nombre: None

    motivo = montaje.asistente.open(montaje.copia)

    assert motivo is not None and "code" in motivo
    assert montaje.lanzados == []


def test_si_la_ventana_no_aparece_se_dice_y_no_se_teclea(montaje):
    montaje.asistente._spawner = lambda argv, entorno: None  # se lanza pero no sale ninguna ventana

    motivo = montaje.asistente.open(montaje.copia)

    assert motivo == "La ventana del asistente no aparecio"
    assert montaje.asistente.window_id is None
    assert montaje.asistente.send("Lee el fichero") is not None
    assert montaje.teclado.pulsado == []


def test_si_no_queda_en_el_monitor_de_pruebas_se_cierra_y_se_dice(montaje, monkeypatch):
    monkeypatch.setattr(montaje.escritorio, "move_window_to_display",
                        lambda ventana, monitor: PlatformResult.failure(PlatformErrorCode.NOT_SUPPORTED, "no se mueve"))

    motivo = montaje.asistente.open(montaje.copia)

    assert motivo is not None and "monitor de pruebas" in motivo
    assert ("cerrar", NUEVA) in montaje.escritorio.pedidos
    assert montaje.asistente.alive() is False


# ---------------------------------------------------------------------------
# Enviar: nunca sin el foco de la ventana del ciclo
# ---------------------------------------------------------------------------


def test_enviar_abre_un_chat_nuevo_teclea_la_linea_y_la_envia_en_ese_orden(montaje):
    montaje.asistente.open(montaje.copia)

    assert montaje.asistente.send("Lee el fichero .jarvis/prompt_1.md") is None

    assert montaje.teclado.pulsado == [
        ("acorde", ("ctrl", "alt", "shift", "j"), NUEVA),
        ("texto", "Lee el fichero .jarvis/prompt_1.md", NUEVA),
        ("tecla", "enter", NUEVA),
    ]


@pytest.mark.parametrize("estropear, motivo", [
    (lambda m: setattr(m.escritorio, "activa_de_verdad", False), "no tiene el foco"),
    (lambda m: setattr(m.escritorio.ventanas[NUEVA], "pid", 99), "cambiado de proceso"),
    (lambda m: setattr(m.escritorio.ventanas[NUEVA], "display_id", "pantalla-1"), "monitor de pruebas"),
    (lambda m: m.escritorio.ventanas.pop(NUEVA), "ya no existe"),
])
def test_si_la_ventana_del_ciclo_no_es_la_que_tiene_el_foco_no_se_teclea_nada(montaje, estropear, motivo):
    montaje.asistente.open(montaje.copia)
    montaje.escritorio.en_frente = PERSONAL
    estropear(montaje)

    resultado = montaje.asistente.send("Lee el fichero")

    assert resultado is not None and motivo in resultado
    assert montaje.teclado.pulsado == []


@pytest.mark.parametrize("linea", ["", "dos\nlineas", "con e\u00f1e"])
def test_solo_se_teclea_una_linea_ascii(montaje, linea):
    montaje.asistente.open(montaje.copia)

    assert montaje.asistente.send(linea) is not None
    assert montaje.teclado.pulsado == []


def test_si_una_pulsacion_falla_se_dice_y_no_se_sigue(montaje, monkeypatch):
    montaje.asistente.open(montaje.copia)
    monkeypatch.setattr(keyboard, "type_text", lambda texto, window_id=None: False)

    resultado = montaje.asistente.send("Lee el fichero")

    assert resultado == "No se pudo teclear la linea en la ventana del asistente: no tiene el foco"
    assert [paso[0] for paso in montaje.teclado.pulsado] == ["acorde"]  # no llega a pulsar enter


# ---------------------------------------------------------------------------
# Cerrar
# ---------------------------------------------------------------------------


def test_cerrar_solo_cierra_la_ventana_del_ciclo(montaje):
    montaje.asistente.open(montaje.copia)

    montaje.asistente.close()
    montaje.asistente.close()  # cerrar dos veces no hace nada mas

    assert [pedido for pedido in montaje.escritorio.pedidos if pedido[0] == "cerrar"] == [("cerrar", NUEVA)]
    assert list(montaje.escritorio.ventanas) == [PERSONAL]
    assert montaje.asistente.alive() is False
