# -*- coding: ascii -*-
"""
JARVIS se oye a si mismo: dice unas frases con su voz y las transcribe con su oido.

Uso (desde la raiz del proyecto): ``python scripts/probar_voz.py``

No suena ni usa el microfono, asi que no hace falta nadie delante. Dice si se entiende lo
que habla (las cifras, la enie y la jota) y si entiende las ordenes. Codigo 1 si alguna
frase no se reconoce. Lo lanza la prueba global.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, List

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

FRASES = ("abre la calculadora", "cierra el bloc de notas", "tengo 23 correos nuevos",
          "el ni\u00f1o juega ma\u00f1ana en el jard\u00edn")
# Con una letra o una palabra corta cambiada, la frase sigue siendo la misma.
PARECIDO = 0.7
# shortcut: comparacion para decidir que sonidos usa la voz; quitarla cuando este decidido.
OTRAS_FRASES = ("He hecho 1 de 2 pasos", "No encuentro esa aplicaci\u00f3n", "Voz cambiada a Dora", "Se puede perder lo que no est\u00e9 guardado")
SONIDOS_INGLESES = str.maketrans({"\u027e": "\u0279", "r": "\u0279", "\u03b8": "s", "x": "h"})


def _letras(texto: str) -> str:
    """Solo letras, cifras y espacios, en minusculas y sin tildes."""
    llano = unicodedata.normalize("NFD", texto.lower())
    return " ".join("".join(c for c in llano if c.isalnum() or c.isspace()).split())


def parecido(dicho: str, oido: str) -> float:
    return SequenceMatcher(None, _letras(dicho), _letras(oido)).ratio()


def _escuchar(boca: Any, oido: Any, frase: str, carpeta: Path) -> str:
    """Lo que entiende el oido de JARVIS cuando la boca dice ``frase``."""
    from src.mouth import speaker

    audios: List[str] = []

    def guardar(ruta: str, _segundos: float) -> None:
        audios.append(str(shutil.copy(ruta, carpeta / ("%d.wav" % len(audios)))))

    sonar = speaker._play_wav
    speaker._play_wav = guardar  # en vez de sonar, se guarda
    try:
        boca.speak(frase)
    finally:
        speaker._play_wav = sonar
    return " ".join(str(oido.execute(audio).get("text") or "") for audio in audios)


def _comparar(boca: Any, oido: Any, carpeta: Path) -> None:
    """Cuanto se entienden las mismas frases con los sonidos del espanol y con los mas parecidos del ingles."""
    from src.mouth import speaker

    espanoles = speaker.spanish_sounds
    for nombre, sonidos in (("espanoles", espanoles), ("ingleses", lambda texto: espanoles(texto).translate(SONIDOS_INGLESES))):
        speaker.spanish_sounds = sonidos
        try:
            oidas = [(frase, _escuchar(boca, oido, frase, carpeta)) for frase in FRASES + OTRAS_FRASES]
        finally:
            speaker.spanish_sounds = espanoles
        notas = [parecido(frase, oida) for frase, oida in oidas]
        print("COMPARACION sonidos %s: media %.2f" % (nombre, sum(notas) / len(notas)))
        for (frase, oida), nota in zip(oidas, notas):
            print("    %.2f  %r -> %r" % (nota, frase, oida))


def main() -> int:
    from src.ear import Ear
    from src.mouth import Mouth

    boca, orejas = Mouth(), Ear()
    print("Voz: %s, con el motor %s" % (boca.get_current_voice(), boca.tts_engine if boca.tts_engine == "pyttsx3" else "propio"))
    bien = 0
    with tempfile.TemporaryDirectory() as carpeta:
        for frase in FRASES:
            oido = _escuchar(boca, orejas.transcription_node, frase, Path(carpeta))
            nota = parecido(frase, oido)
            bien += nota >= PARECIDO
            print("%s  dice %r y oye %r (%.2f)" % ("BIEN" if nota >= PARECIDO else "MAL ", frase, oido, nota))
        _comparar(boca, orejas.transcription_node, Path(carpeta))
    print("RESUMEN: %d de %d frases se entienden; microfono: %s" % (
        bien, len(FRASES), orejas.check_audio_input().get("status")))
    return 0 if bien == len(FRASES) else 1


if __name__ == "__main__":
    sys.exit(main())
