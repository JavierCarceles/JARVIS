#!/bin/bash
# Doble clic en Finder y nada mas: scripts/prueba_global.py lo hace todo solo y sube el
# resultado a GitHub. Aqui solo se busca el Python del proyecto.
cd "$(dirname "$0")" || exit 1

buscar() {
    for c in venv/bin/python .venv/bin/python python3.14 python3 /opt/homebrew/bin/python3.14 /usr/local/bin/python3.14; do
        if command -v "$c" >/dev/null 2>&1 && \
           "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,14) else 1)' 2>/dev/null; then
            PYCMD="$c"
            return
        fi
    done
}

PYCMD=""
buscar
if [ -z "$PYCMD" ] && command -v brew >/dev/null 2>&1; then
    echo "Falta Python 3.14: lo instalo."
    brew install python@3.14
    buscar
fi

# Entre llaves: la prueba puede bajar una version nueva de este fichero mientras se ejecuta.
{
    if [ -n "$PYCMD" ]; then
        "$PYCMD" scripts/prueba_global.py "$@"
    else
        echo "No encuentro Python 3.14 (el de macOS es mas antiguo). Instalalo desde https://www.python.org/downloads/macos/"
    fi
    echo
    read -r -p "Pulsa Enter para cerrar..." _
    exit
}
