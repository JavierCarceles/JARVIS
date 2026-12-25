"""Mide el reconocimiento de voz con el corpus local (roadmap 4.5.6.2).

Uso (desde la raiz del proyecto, con el entorno virtual):

    python scripts/medir_corpus_voz.py                      # data/ear/corpus/manifiesto.json
    python scripts/medir_corpus_voz.py otro.json --guardar resultado.json

El manifiesto es una lista de frases:

    [{"referencia": "abre visual studio code", "audio": "001.wav",
      "transcrito": "abre bisual estudio cod", "aplicacion": "Visual Studio Code", "intencion": "abre"}]

``audio`` (ruta relativa al manifiesto) solo hace falta si no hay ``transcrito``:
entonces se transcribe con el mismo modelo y configuracion que usa JARVIS y el
texto se guarda en el manifiesto para no repetirlo. El corpus y los resultados
se quedan en este equipo (``data/ear/`` esta fuera de git).
"""

import argparse
import json
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))


def _transcribir_pendientes(ruta: Path) -> None:
    """Rellena ``transcrito`` de las frases que solo tienen audio."""
    frases = json.loads(ruta.read_text(encoding="utf-8-sig"))
    pendientes = [f for f in frases if isinstance(f, dict) and f.get("audio") and not f.get("transcrito")]
    if not pendientes:
        return
    from src.ear.listener import TranscriptionNode

    nodo = TranscriptionNode("corpus")
    for frase in pendientes:
        resultado = nodo.execute(str(ruta.parent / frase["audio"]))
        if not resultado.get("success"):
            sys.exit("No se pudo transcribir %s: %s" % (frase["audio"], resultado.get("error")))
        frase["transcrito"] = resultado["text"]
    ruta.write_text(json.dumps(frases, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("manifiesto", nargs="?", default=str(RAIZ / "data" / "ear" / "corpus" / "manifiesto.json"))
    parser.add_argument("--guardar", help="fichero JSON donde dejar el resultado")
    opciones = parser.parse_args()
    ruta = Path(opciones.manifiesto)
    if not ruta.exists():
        sys.exit("No existe el corpus %s (ver la cabecera de este script)" % ruta)

    from src.ear.evaluation import evaluate_corpus, load_corpus
    from src.ear.learned_corrections import LearnedCorrections
    from src.ear.vocabulary import collect_vocabulary

    _transcribir_pendientes(ruta)
    resultado = evaluate_corpus(load_corpus(ruta), collect_vocabulary(), LearnedCorrections().active_mapping())
    texto = json.dumps(resultado, ensure_ascii=False, indent=2)
    sys.stdout.write(texto + "\n")
    if opciones.guardar:
        Path(opciones.guardar).write_text(texto, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
