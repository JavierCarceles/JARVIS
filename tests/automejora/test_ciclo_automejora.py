# -*- coding: ascii -*-
"""
Ciclo completo de automejora con el proveedor y el asistente doblados (19, 20).

Proyecto de juguete en ``tmp_path`` (codigo, tests, README y ``mejora/`` con
puntero, reglas, roadmap y registros). El proveedor devuelve el paquete que
el test le da; el asistente, al recibir una linea, hace en la copia de
trabajo lo que el test le programa y deja su fichero de resultado. Se
comprueba que los prompts salen de uno en uno y en orden, que al proyecto
solo llega lo validado, los reintentos, la cancelacion, el reinicio sin
reenvios a ciegas y como avanza el puntero. No hay red, ni VS Code, ni pytest.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

import pytest

from src.automejora import ciclo, operacion, workspace
from src.automejora.puntero import read_pointer

ROADMAP = """FASE 1 [DIFICULTAD: 5/10] ? PRIMERA
1.1 [DIFICULTAD: 5/10] ? GRUPO
1.1.1 [DIFICULTAD: 2/10] Hoja a.
1.1.2 [DIFICULTAD: 2/10] Hoja b.
1.2 [DIFICULTAD: 4/10] Hoja suelta.
"""
PUNTERO = "ESTADO\nCURRENT_PHASE: 1.1\nCURRENT_WORK_UNIT: {unidad}\nCURRENT_WORK_STATUS: PENDIENTE\nLAST_COMPLETED_UNIT: {ultima}\n\nResto.\n"


def _prompt(numero: int, tipo: str, rutas: List[str], depende: List[str], unidad: str = "1.1.1",
            **campos: Any) -> Dict[str, Any]:
    prompt = {
        "id": f"P{numero}", "tipo": tipo, "objetivo": f"Objetivo {numero}", "unidad": unidad, "dificultad": 3,
        "depende_de": depende, "contexto": f"Contexto {numero}", "rutas": rutas, "restricciones": "",
        "aceptacion": "Los tests pasan", "tests": ["tests/test_demo.py"], "evidencia_real": "",
        "parada": "Para si falta algo", "instrucciones": f"Haz el cambio numero {numero}",
    }
    prompt.update(campos)
    return prompt


def _paquete(unidad: str = "1.1.1", **cambios_del_primero: Any) -> Dict[str, Any]:
    return {"version": 1, "aclaracion": "", "prompts": [
        _prompt(1, "implementacion", ["src/demo.py", "src/viejo.py"], [], unidad, **cambios_del_primero),
        _prompt(2, "implementacion", ["src/nuevo.py"], ["P1"], unidad),
        _prompt(3, "tests", ["tests/test_demo.py"], ["P2"], unidad),
    ]}


class _Proveedor:
    def __init__(self, *respuestas: Any) -> None:
        self.respuestas = list(respuestas)
        self.solicitudes: List[str] = []

    def __call__(self, solicitud: str, gastado: int) -> Any:
        del gastado
        self.solicitudes.append(solicitud)
        respuesta = self.respuestas.pop(0) if len(self.respuestas) > 1 else self.respuestas[0]
        if isinstance(respuesta, dict):
            return SimpleNamespace(ok=True, text=json.dumps(respuesta), code="", detail="", input_tokens=100,
                                   output_tokens=50, reasoning="confirmado")
        return SimpleNamespace(ok=False, text="", code=respuesta, detail="", input_tokens=0, output_tokens=0,
                               reasoning="no_confirmado")


class _Asistente:
    """Asistente doble: por cada prompt hace en la copia lo programado y deja su resultado."""

    def __init__(self, entorno: Any) -> None:
        self.entorno = entorno
        self.auditoria: Optional[str] = None
        self.copia: Optional[Path] = None
        self.envios: List[str] = []
        self.estados_al_enviar: List[Any] = []
        self.cierres = 0
        self.acciones: Dict[str, Callable[[Path], None]] = {
            "P1": lambda copia: (copia / "src" / "demo.py").write_text("VALOR = 2\n", encoding="utf-8"),
            "P2": lambda copia: (copia / "src" / "nuevo.py").write_text("NUEVO = 3\n", encoding="utf-8"),
            "P3": lambda copia: (copia / "tests" / "test_demo.py").write_text("def test_b():\n    assert True\n",
                                                                           encoding="utf-8"),
        }
        self.resultado = "COMPLETED"
        self.codificacion = "utf-8"
        self.al_enviar: Optional[Callable[[], None]] = None

    def audit(self) -> Optional[str]:
        return self.auditoria

    def open(self, copia: Path) -> Optional[str]:
        self.copia = copia
        return None

    def alive(self) -> bool:
        return self.copia is not None

    def close(self) -> None:
        self.cierres += 1
        self.copia = None

    def send(self, linea: str) -> Optional[str]:
        envio = linea.split("prompt_")[1].split(".md")[0]
        self.envios.append(envio)
        guardada = json.loads(self.entorno.deps.operation_file.read_text(encoding="utf-8"))
        self.estados_al_enviar.append(
            (guardada["estado"], [item["id"] for item in guardada["prompts"] if item["estado"] == "ENVIADO"]))
        if self.al_enviar is not None:
            self.al_enviar()
        assert self.copia is not None
        self.acciones[envio.split("-")[-2]](self.copia)
        if self.resultado:
            (self.copia / ".jarvis" / f"resultado_{envio}.json").write_text(
                json.dumps({"envio": envio, "estado": self.resultado, "resumen": "hecho", "ficheros": []}),
                encoding=self.codificacion)
        return None


class _Entorno:
    def __init__(self, tmp_path: Path, monkeypatch: Any, unidad: str = "1.1.1", ultima: str = "1.0.9") -> None:
        temporal = tmp_path / "temporal"
        temporal.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temporal))  # las copias de trabajo, dentro del test
        raiz = tmp_path / "proyecto"
        for carpeta in ("src", "tests", "docs/readme", "mejora"):
            (raiz / carpeta).mkdir(parents=True)
        self.raiz = raiz
        self.escribir("src/demo.py", "VALOR = 1\n")
        self.escribir("src/viejo.py", "VIEJO = 0\n")
        self.escribir("tests/test_demo.py", "def test_a():\n    assert True\n")
        self.escribir("docs/readme/README.md", "# Demo\n\n## 1. Que es\nUn proyecto de juguete.\n")
        self.escribir("mejora/prompt_mejoraActual.txt", PUNTERO.format(unidad=unidad, ultima=ultima))
        self.escribir("mejora/prompt_JARVIS_reglas.txt", "REGLAS: ninguna.\n")
        self.escribir("mejora/prompt_JARVIS_roadmap.txt", ROADMAP)
        self.escribir("mejora/prompt_JARVIS_registros.txt", "REGISTROS\n")
        self.proveedor = _Proveedor(_paquete(unidad if unidad != "NINGUNA" else ""))
        self.asistente = _Asistente(self)
        self.tests: List[bool] = []          # resultados programados de los tests (por defecto pasan)
        self.al_probar: Optional[Callable[[], None]] = None
        self.respuestas: List[bool] = []     # respuestas programadas del usuario (por defecto, no)
        self.preguntas: List[str] = []
        reloj = iter(range(0, 10 ** 9, 600))
        self.deps = ciclo.Deps(
            project_root=raiz, data_dir=tmp_path / "datos", provider=self.proveedor, assistant=self.asistente,
            run_tests=self._probar, ask=self._preguntar, process_alive=lambda pid: False,
            sleep=lambda segundos: None, clock=lambda: float(next(reloj)),
        )

    def escribir(self, ruta: str, texto: str) -> None:
        (self.raiz / ruta).write_text(texto, encoding="utf-8")

    def leer(self, ruta: str) -> str:
        return (self.raiz / ruta).read_text(encoding="utf-8")

    def puntero(self) -> Any:
        return read_pointer(self.leer("mejora/prompt_mejoraActual.txt"))

    def _probar(self, copia: Path, tests: Any) -> Any:
        del copia, tests
        if self.al_probar is not None:
            self.al_probar()
        return (self.tests.pop(0) if self.tests else True), "salida de los tests"

    def _preguntar(self, pregunta: str) -> bool:
        self.preguntas.append(pregunta)
        return self.respuestas.pop(0) if self.respuestas else False

    def nueva(self) -> Dict[str, Any]:
        return operacion.new_operation("anade un modo oscuro", self.puntero(), 1, "20261225T040000")

    def guardada(self) -> Dict[str, Any]:
        return json.loads(self.deps.operation_file.read_text(encoding="utf-8"))

    def estados(self, op: Dict[str, Any]) -> List[str]:
        return [item["estado"] for item in op["prompts"]]


@pytest.fixture
def entorno(tmp_path, monkeypatch) -> _Entorno:
    return _Entorno(tmp_path, monkeypatch)


# ---------------------------------------------------------------------------
# El ciclo entero
# ---------------------------------------------------------------------------


def test_tres_prompts_encadenados_se_aplican_de_uno_en_uno_y_el_puntero_avanza(entorno):
    op = entorno.nueva()

    dicho = ciclo.run(op, entorno.deps)

    assert [envio.split("-")[-2:] for envio in entorno.asistente.envios] == [["P1", "1"], ["P2", "1"], ["P3", "1"]]
    # Cada envio sale con la operacion guardada en EXECUTING y ese unico prompt enviado.
    assert entorno.asistente.estados_al_enviar == [("EXECUTING", ["P1"]), ("EXECUTING", ["P2"]), ("EXECUTING", ["P3"])]
    assert entorno.leer("src/demo.py") == "VALOR = 2\n"
    assert entorno.leer("src/nuevo.py") == "NUEVO = 3\n"
    assert "test_b" in entorno.leer("tests/test_demo.py")
    assert (op["paso"], op["estado"], op["causa"]) == ("cerrada", "READY", None)
    assert entorno.estados(op) == ["CERRADO"] * 3
    assert op["unidades"] == [{"unidad": "1.1.1", "estado": "IMPLEMENTADA"}]
    puntero = entorno.puntero()
    assert (puntero.unit, puntero.status, puntero.last_completed) == ("1.1.2", "PENDIENTE", "1.1.1")
    registros = entorno.leer("mejora/prompt_JARVIS_registros.txt")
    assert registros.startswith("REGISTROS\n")
    assert "REGISTRO DE UNIDAD: 1.1.1" in registros and "ESTADO FINAL: 1.1.1 - IMPLEMENTADA" in registros
    carpeta = entorno.deps.folder(op)
    assert (carpeta / "informe.txt").is_file() and (carpeta / "solicitud.txt").is_file()
    respaldo = carpeta / "respaldo" / entorno.asistente.envios[0] / "ficheros" / "src" / "demo.py"
    assert respaldo.read_text(encoding="utf-8") == "VALOR = 1\n"
    assert (carpeta / "mejora" / "prompt_mejoraActual.txt").read_text(encoding="utf-8").count("PENDIENTE") == 1
    assert dicho.startswith("Mejora terminada: 3 pasos aplicados y 1 unidades cerradas.")
    assert "[CMD:" not in dicho
    assert op["uso"]["tokens_reales"] == 150 and op["uso"]["llamadas"] == 1
    assert list(Path(tempfile.gettempdir()).iterdir()) == []  # las copias de trabajo se borran al acabar


def test_terminado_el_ciclo_no_empieza_otro(entorno):
    op = entorno.nueva()
    ciclo.run(op, entorno.deps)
    envios = list(entorno.asistente.envios)

    ciclo.run(op, entorno.deps)

    assert entorno.asistente.envios == envios
    assert len(entorno.proveedor.solicitudes) == 1


def test_el_prompt_que_recibe_el_asistente_lleva_las_reglas_maestras_y_su_tarea(entorno):
    vistos: List[str] = []
    entorno.asistente.al_enviar = lambda: vistos.extend(
        ruta.read_text(encoding="utf-8") for ruta in sorted((entorno.asistente.copia / ".jarvis").glob("prompt_*.md")))

    ciclo.run(entorno.nueva(), entorno.deps)

    assert vistos[0].startswith("REGLAS QUE NO PUEDES CAMBIAR")
    assert "INSTRUCCIONES: Haz el cambio numero 1" in vistos[0]
    assert "RUTAS: src/demo.py; src/viejo.py" in vistos[0]


# ---------------------------------------------------------------------------
# Nada se abre ni se cambia si la propuesta no vale
# ---------------------------------------------------------------------------


def test_un_paquete_invalido_no_abre_nada_ni_cambia_nada(entorno):
    entorno.proveedor.respuestas = [{"version": 1, "aclaracion": "", "prompts": [_prompt(1, "analisis", [], [])]}]
    antes = workspace.manifest(entorno.raiz)
    op = entorno.nueva()

    dicho = ciclo.run(op, entorno.deps)

    assert (op["paso"], entorno.asistente.envios, entorno.asistente.copia) == ("cancelada", [], None)
    assert "entre 2 y 12" in op["causa"]
    assert workspace.manifest(entorno.raiz) == antes
    assert dicho.startswith("No he cambiado nada.")
    assert operacion.is_active(op) is False


def test_si_el_proveedor_falla_se_puede_reanudar_sin_repetir_la_solicitud(entorno):
    entorno.proveedor.respuestas = ["sin_conexion", _paquete()]
    op = entorno.nueva()

    dicho = ciclo.run(op, entorno.deps)

    assert (op["paso"], entorno.asistente.envios) == ("propuesta", [])
    assert "sin_conexion" in op["causa"] and "repite la orden" in dicho
    solicitud = (entorno.deps.folder(op) / "solicitud.txt").read_text(encoding="utf-8")

    op["causa"] = None  # lo que hace la orden de voz al continuar
    ciclo.run(op, entorno.deps)

    assert op["paso"] == "cerrada"
    assert entorno.proveedor.solicitudes == [solicitud, solicitud]


def test_una_aclaracion_se_dice_y_no_hay_cola_ni_cambios(entorno):
    entorno.proveedor.respuestas = [{"version": 1, "aclaracion": "En que pantalla lo quieres?", "prompts": []}]
    op = entorno.nueva()

    dicho = ciclo.run(op, entorno.deps)

    assert (op["paso"], op["prompts"], entorno.asistente.envios) == ("aclaracion", [], [])
    assert "En que pantalla lo quieres?" in dicho


def test_sin_asistente_auditado_no_se_crea_la_copia_ni_se_toca_el_estado(entorno):
    entorno.asistente.auditoria = "El asistente no esta auditado"
    antes = workspace.manifest(entorno.raiz)
    op = entorno.nueva()

    dicho = ciclo.run(op, entorno.deps)

    assert (op["paso"], op["prompts"], op["workspace"]) == ("cola", [], "")
    assert op["causa"] == "El asistente no esta auditado" and "no esta auditado" in dicho
    assert workspace.manifest(entorno.raiz) == antes


# ---------------------------------------------------------------------------
# Lo que hace el asistente se comprueba antes de incorporarlo
# ---------------------------------------------------------------------------


def test_un_cambio_fuera_de_las_rutas_autorizadas_no_se_incorpora_y_bloquea_la_hoja(entorno):
    entorno.asistente.acciones["P1"] = lambda copia: (copia / "tests" / "test_demo.py").write_text("x = 1\n",
                                                                                               encoding="utf-8")
    antes = entorno.leer("tests/test_demo.py")
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert entorno.estados(op) == ["BLOQUEADO", "EN_COLA", "EN_COLA"]
    assert "violacion" in op["causa"] and "tests/test_demo.py" in op["causa"]
    assert entorno.leer("tests/test_demo.py") == antes
    puntero = entorno.puntero()
    assert (puntero.unit, puntero.status) == ("1.1.1", "BLOQUEADA")
    assert len(entorno.asistente.envios) == 1  # una violacion no se reintenta


def test_un_cambio_en_mejora_tampoco_pasa(entorno):
    entorno.asistente.acciones["P1"] = lambda copia: (copia / "mejora" / "prompt_JARVIS_roadmap.txt").write_text(
        "TODO HECHO\n", encoding="utf-8")
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert entorno.estados(op)[0] == "BLOQUEADO"
    assert entorno.leer("mejora/prompt_JARVIS_roadmap.txt") == ROADMAP


def test_si_los_tests_fallan_una_vez_se_repite_en_una_copia_limpia_con_otro_envio(entorno):
    entorno.tests = [False]
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert [envio.split("-")[-2:] for envio in entorno.asistente.envios[:2]] == [["P1", "1"], ["P1", "2"]]
    assert op["paso"] == "cerrada"
    assert entorno.asistente.cierres >= 2  # la instancia se cierra antes de reenviar
    assert entorno.leer("src/demo.py") == "VALOR = 2\n"


def test_si_fallan_dos_veces_el_prompt_queda_bloqueado_y_nada_se_incorpora(entorno):
    entorno.tests = [False, False]
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert entorno.estados(op) == ["BLOQUEADO", "EN_COLA", "EN_COLA"]
    assert len(entorno.asistente.envios) == 2  # como mucho dos envios
    assert "tests_fallidos" in op["causa"]
    assert entorno.leer("src/demo.py") == "VALOR = 1\n"


def test_un_py_que_no_compila_no_se_incorpora(entorno):
    entorno.asistente.acciones["P1"] = lambda copia: (copia / "src" / "demo.py").write_text("def roto(:\n",
                                                                                           encoding="utf-8")
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert entorno.estados(op)[0] == "BLOQUEADO" and "sintaxis" in op["causa"]
    assert entorno.leer("src/demo.py") == "VALOR = 1\n"


@pytest.mark.parametrize("respuesta, queda", [(False, True), (True, False)])
def test_un_borrado_solo_se_aplica_si_el_usuario_dice_que_si(entorno, respuesta, queda):
    entorno.asistente.acciones["P1"] = lambda copia: (copia / "src" / "viejo.py").unlink()
    entorno.respuestas = [respuesta]
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert (entorno.raiz / "src" / "viejo.py").exists() is queda
    assert "src/viejo.py" in entorno.preguntas[0]
    assert entorno.estados(op)[0] == ("BLOQUEADO" if queda else "CERRADO")
    if not queda:
        respaldo = entorno.deps.folder(op) / "respaldo" / entorno.asistente.envios[0] / "ficheros" / "src" / "viejo.py"
        assert respaldo.read_text(encoding="utf-8") == "VIEJO = 0\n"


def test_si_alguien_cambia_el_proyecto_mientras_tanto_no_se_incorpora_nada(entorno):
    entorno.asistente.al_enviar = lambda: entorno.escribir("src/demo.py", "VALOR = 'lo he tocado yo'\n")
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert entorno.estados(op)[0] == "BLOQUEADO" and "proyecto_cambiado" in op["causa"]
    assert entorno.leer("src/demo.py") == "VALOR = 'lo he tocado yo'\n"


def test_lo_que_el_usuario_edita_durante_los_tests_no_se_pisa(entorno):
    entorno.al_probar = lambda: entorno.escribir("src/demo.py", "VALOR = 'lo he tocado yo'\n")
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert entorno.estados(op)[0] == "BLOQUEADO" and "proyecto_cambiado" in op["causa"]
    assert entorno.leer("src/demo.py") == "VALOR = 'lo he tocado yo'\n"


def test_lo_que_el_usuario_edita_llega_a_la_copia_del_siguiente_prompt(entorno):
    """La copia se reutiliza entre prompts: con una edicion por medio hay que empezar de una nueva."""
    def editar() -> None:
        entorno.al_probar = None
        entorno.escribir("src/viejo.py", "VIEJO = 'lo he tocado yo'\n")

    visto: List[str] = []

    def segundo(copia: Path) -> None:
        visto.append((copia / "src" / "viejo.py").read_text(encoding="utf-8"))
        (copia / "src" / "nuevo.py").write_text("NUEVO = 3\n", encoding="utf-8")

    entorno.al_probar = editar
    entorno.asistente.acciones["P2"] = segundo
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert visto == ["VIEJO = 'lo he tocado yo'\n"]
    assert entorno.leer("src/viejo.py") == "VIEJO = 'lo he tocado yo'\n"
    assert op["paso"] == "cerrada"


def test_si_la_copia_cambia_despues_de_probarla_no_se_incorpora(entorno):
    entorno.al_probar = lambda: (entorno.asistente.copia / "src" / "demo.py").write_text("SIN_PROBAR = 1\n",
                                                                                      encoding="utf-8")
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert len(entorno.asistente.envios) == 2  # se repite una vez en una copia limpia
    assert entorno.estados(op)[0] == "BLOQUEADO" and "copia_cambiada" in op["causa"]
    assert entorno.leer("src/demo.py") == "VALOR = 1\n"


def test_codigo_sin_tests_no_entra_aunque_la_ruta_sea_de_documentacion(entorno):
    propuesta = _paquete()
    propuesta["prompts"][0].update(tipo="documentacion", rutas=["docs"], tests=[])
    entorno.proveedor.respuestas = [propuesta]
    entorno.asistente.acciones["P1"] = lambda copia: (copia / "docs" / "util.py").write_text("X = 1\n", encoding="utf-8")
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert entorno.estados(op)[0] == "BLOQUEADO" and "sin_tests" in op["causa"]
    assert not (entorno.raiz / "docs" / "util.py").exists()


def test_un_resultado_escrito_por_powershell_tambien_se_lee(entorno):
    entorno.asistente.codificacion = "utf-16"
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert op["paso"] == "cerrada"


def test_si_el_asistente_no_termina_se_agota_el_tiempo_y_se_reintenta_una_sola_vez(entorno):
    entorno.asistente.resultado = ""  # nunca deja su fichero de resultado
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert len(entorno.asistente.envios) == 2
    assert entorno.estados(op)[0] == "BLOQUEADO" and "timeout" in op["causa"]


def test_una_unidad_que_pide_evidencia_real_no_se_da_por_implementada(entorno):
    entorno.proveedor.respuestas = [_paquete(evidencia_real="Comprobar la ventana en el segundo monitor")]
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert entorno.estados(op) == ["CERRADO"] * 3  # los cambios validados si se aplican
    assert op["unidades"] == [{"unidad": "1.1.1", "estado": "NO VERIFICADA"}]
    puntero = entorno.puntero()
    assert (puntero.unit, puntero.status) == ("1.1.1", "BLOQUEADA")
    assert "IMPLEMENTADA" not in entorno.leer("mejora/prompt_JARVIS_registros.txt")
    assert "comprobacion real" in op["causa"]


# ---------------------------------------------------------------------------
# Cortes: cancelar, reiniciar y puntero movido a mano
# ---------------------------------------------------------------------------


def test_cancelar_durante_la_espera_guarda_el_estado_y_no_incorpora_nada(entorno):
    entorno.asistente.resultado = ""
    entorno.asistente.al_enviar = entorno.deps.cancel.set
    op = entorno.nueva()

    dicho = ciclo.run(op, entorno.deps)

    assert entorno.estados(op) == ["EN_COLA"] * 3  # el prompt vuelve a la cola sin gastar intento
    assert (op["estado"], op["prompts"][0]["intentos"]) == ("READY", 0)
    assert entorno.leer("src/demo.py") == "VALOR = 1\n"
    assert entorno.guardada()["paso"] == "cola"
    assert dicho.startswith("Mejora interrumpida")


def test_tras_un_corte_justo_antes_de_teclear_no_se_reenvia_a_ciegas(entorno, tmp_path, monkeypatch):
    def se_corta() -> None:
        raise KeyboardInterrupt("se va la luz")

    entorno.asistente.al_enviar = se_corta
    op = entorno.nueva()
    with pytest.raises(KeyboardInterrupt):
        ciclo.run(op, entorno.deps)
    guardada = entorno.guardada()
    assert (guardada["estado"], [item["estado"] for item in guardada["prompts"]][0]) == ("EXECUTING", "ENVIADO")

    # Proceso nuevo: otra instancia del asistente (sin ventana) y la operacion leida del fichero.
    entorno.asistente = _Asistente(entorno)
    entorno.deps.assistant = entorno.asistente
    ciclo.run(guardada, entorno.deps)

    assert [envio.split("-")[-2:] for envio in entorno.asistente.envios][0] == ["P1", "2"]  # un envio nuevo, no el viejo
    assert guardada["paso"] == "cerrada"
    assert entorno.leer("src/demo.py") == "VALOR = 2\n"


def test_un_prompt_bloqueado_se_repite_al_continuar_desde_una_copia_limpia(entorno):
    bien = entorno.asistente.acciones["P1"]
    entorno.asistente.acciones["P1"] = lambda copia: (copia / "main.py").write_text("X = 1\n", encoding="utf-8")
    op = entorno.nueva()
    ciclo.run(op, entorno.deps)
    assert entorno.estados(op)[0] == "BLOQUEADO" and "violacion" in op["causa"]
    assert entorno.asistente.copia is None  # parada la mejora, su ventana no se queda trabajando

    entorno.asistente.acciones["P1"] = bien
    op["causa"] = None  # lo que hace la orden de voz al continuar
    ciclo.run(op, entorno.deps)

    assert [envio.split("-")[-2:] for envio in entorno.asistente.envios[:2]] == [["P1", "1"], ["P1", "2"]]
    assert op["paso"] == "cerrada"
    assert not (entorno.raiz / "main.py").exists()
    assert entorno.puntero().last_completed == "1.1.1"


REGISTROS = "mejora/prompt_JARVIS_registros.txt"


def test_si_falla_el_cierre_de_la_unidad_se_cierra_al_continuar_sin_repetir_el_trabajo(entorno, monkeypatch):
    sustituir = workspace.replace_verified

    def registros_abiertos(ruta: Path, texto: str, copia: Path) -> None:
        if ruta.name == Path(REGISTROS).name:
            raise PermissionError("lo tiene abierto otro programa")
        sustituir(ruta, texto, copia)

    op = entorno.nueva()
    with monkeypatch.context() as parche:
        parche.setattr(workspace, "replace_verified", registros_abiertos)
        ciclo.run(op, entorno.deps)
    assert (entorno.estados(op), op["unidades"]) == (["CERRADO"] * 3, [])

    op["causa"] = None
    dicho = ciclo.run(op, entorno.deps)

    assert "1 unidades cerradas" in dicho
    assert len(entorno.asistente.envios) == 3
    assert entorno.leer(REGISTROS).count("REGISTRO DE UNIDAD: 1.1.1") == 1
    assert entorno.puntero().last_completed == "1.1.1"


def test_repetir_el_cierre_de_una_unidad_no_duplica_nada(entorno):
    """Un corte entre escribir el registro y guardar la operacion hace que el cierre se repita."""
    op = entorno.nueva()
    ciclo.run(op, entorno.deps)
    escrito = (entorno.leer(REGISTROS), entorno.leer("mejora/prompt_mejoraActual.txt"))
    op["unidades"] = []

    ciclo._close_unit(op, entorno.deps, "1.1.1")

    assert (entorno.leer(REGISTROS), entorno.leer("mejora/prompt_mejoraActual.txt")) == escrito
    assert op["unidades"] == [{"unidad": "1.1.1", "estado": "IMPLEMENTADA"}]


def test_si_el_puntero_se_mueve_a_mano_entre_dos_prompts_la_cola_se_para(entorno):
    def mover_el_puntero() -> None:
        entorno.al_probar = None
        entorno.escribir("mejora/prompt_mejoraActual.txt", PUNTERO.format(unidad="1.2", ultima="1.1.2"))

    entorno.al_probar = mover_el_puntero
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    assert entorno.estados(op) == ["CERRADO", "BLOQUEADO", "EN_COLA"]
    assert "puntero_distinto" in op["causa"] and "apunta a 1.2" in op["causa"]
    assert entorno.puntero().unit == "1.2"  # el puntero que puso el usuario no se toca
    assert len(entorno.asistente.envios) == 1


# ---------------------------------------------------------------------------
# Sin hoja activa: unidades nuevas al final del roadmap
# ---------------------------------------------------------------------------


def test_sin_hoja_activa_la_mejora_es_una_fase_nueva_y_el_puntero_la_recorre(tmp_path, monkeypatch):
    entorno = _Entorno(tmp_path, monkeypatch, unidad="NINGUNA", ultima="1.2")
    op = entorno.nueva()

    ciclo.run(op, entorno.deps)

    roadmap = entorno.leer("mejora/prompt_JARVIS_roadmap.txt")
    assert roadmap.startswith(ROADMAP.rstrip("\n"))  # solo crece por el final
    assert "FASE 2 [DIFICULTAD: 3/10] - MEJORA: anade un modo oscuro" in roadmap
    assert [item["unidad"] for item in op["prompts"]] == ["2.1", "2.2", "2.3"]
    assert op["unidades"] == [{"unidad": unidad, "estado": "IMPLEMENTADA"} for unidad in ("2.1", "2.2", "2.3")]
    puntero = entorno.puntero()
    assert (puntero.unit, puntero.status, puntero.last_completed) == ("NINGUNA", "PENDIENTE", "2.3")
    assert op["paso"] == "cerrada"


def test_un_corte_al_abrir_el_asistente_no_duplica_la_fase_del_roadmap(tmp_path, monkeypatch):
    entorno = _Entorno(tmp_path, monkeypatch, unidad="NINGUNA", ultima="1.2")

    def se_corta(copia: Path) -> None:
        raise KeyboardInterrupt(f"se va la luz al abrir {copia.name}")

    with monkeypatch.context() as parche, pytest.raises(KeyboardInterrupt):
        parche.setattr(entorno.asistente, "open", se_corta)
        ciclo.run(entorno.nueva(), entorno.deps)
    guardada = entorno.guardada()

    ciclo.run(guardada, entorno.deps)

    assert guardada["paso"] == "cerrada"
    assert entorno.leer("mejora/prompt_JARVIS_roadmap.txt").count("MEJORA: anade un modo oscuro") == 1
