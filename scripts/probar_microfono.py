# -*- coding: ascii -*-
"""
Una orden dicha por una persona: que oye JARVIS y que entiende.

Uso (desde la raiz del proyecto): ``python scripts/probar_microfono.py abre la calculadora``

Pide que se diga esa frase, la escucha por el microfono y la pasa por lo mismo que una orden de
verdad, sin ejecutarla. No guarda el sonido, y si oye otra cosa no la escribe. Codigo 0 si es
justo lo que se ha pedido, 1 si no lo es y 2 si no ha hablado nadie. Lo lanza la prueba global.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Optional, Sequence, Tuple

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

# Lo que empieza asi, la prueba global lo ensena por pantalla.
PARA_TI = ">>> "
# Cada escucha dura medio minuto. A la tercera se deja: no hay nadie delante.
ESCUCHAS = 3
# Por debajo no es la frase: es un ruido, la tele u otra conversacion, y se sigue escuchando.
PARECIDO = 0.5


def _llano(texto: str) -> str:
    """Sin tildes, mayusculas ni signos, con los numeros en cifras y sin el "Jarvis" de delante."""
    from src.ear.correction import normalize_text

    return normalize_text(texto, numbers=True).removeprefix("jarvis ")


def _se_parece(frase: str, oido: str) -> bool:
    from src.ear.correction import similarity

    return similarity(_llano(frase), _llano(oido)) >= PARECIDO


def _pedirla(orejas: Any, frase: str) -> None:
    """Desde ahora JARVIS avisa cada vez que se pone a escuchar, y lo hace ``ESCUCHAS`` veces como mucho."""
    escuchar = orejas.detection_node.execute
    avisos = iter(["DI AHORA EN VOZ ALTA: "] + ["No te he oido. Dilo otra vez: "] * (ESCUCHAS - 1))

    def avisando(*cosas: Any) -> Any:
        aviso = next(avisos, None)
        if aviso is None:
            raise KeyboardInterrupt  # cualquier otra cosa se la queda ``Ear.listen``, que no para nunca
        print(PARA_TI + aviso + frase, flush=True)
        return escuchar(*cosas)

    orejas.detection_node.execute = avisando


def _entender(oido: str, registro: Any) -> Tuple[str, bool]:
    """Lo que JARVIS toma por la orden (o lo que pregunta, si duda) y si la da por buena."""
    from src.brain.voice_understanding import DECISION_CONTINUE, get_voice_understanding

    comprension = get_voice_understanding()
    if not comprension.enabled:
        return oido, True
    resultado = comprension.process(oido, registro)
    return str(resultado.text or resultado.reply or ""), resultado.decision == DECISION_CONTINUE


def main(argumentos: Optional[Sequence[str]] = None) -> int:
    from src.ear import Ear

    frase = " ".join(sys.argv[1:] if argumentos is None else argumentos) or "abre la calculadora"
    orejas, oido = Ear(), ""
    _pedirla(orejas, frase)
    try:
        while not _se_parece(frase, oido):
            oido = orejas.listen()
            if oido is None:
                estado = orejas.last_audio_status or {}
                print("RESUMEN: no puedo usar el microfono: %s %s" % (estado.get("detail"), estado.get("instructions")))
                return 1
    except KeyboardInterrupt:
        # Lo oido no se escribe: puede ser una conversacion de la habitacion, y esta salida se publica.
        print("RESUMEN: %s" % ("he oido hablar, pero no la frase pedida" if oido else "no ha hablado nadie"))
        return 1 if oido else 2
    entendido, segura = _entender(oido, orejas.last_transcription)
    bien = segura and _llano(entendido) == _llano(frase)
    print(PARA_TI + "He oido:      " + oido)
    print(PARA_TI + "He entendido: " + entendido)
    print(PARA_TI + ("Es justo lo que te he pedido." if bien else "No es lo que te he pedido: queda apuntado."))
    print("RESUMEN: pedi %r, he oido %r y he entendido %r (confianza %s)" % (
        frase, oido, entendido, getattr(orejas.last_transcription, "confidence", "sin medir")))
    return 0 if bien else 1


if __name__ == "__main__":
    sys.exit(main())
