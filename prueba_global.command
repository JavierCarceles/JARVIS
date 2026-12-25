#!/bin/bash
# Doble clic en Finder. Busca el Python del proyecto y lanza scripts/prueba_global.py,
# que explica en pantalla que hacer en cada paso.
cd "$(dirname "$0")" || exit 1

PYCMD=""
for c in venv/bin/python .venv/bin/python python3.14 python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if command -v "$c" >/dev/null 2>&1 && \
       "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,14) else 1)' 2>/dev/null; then
        PYCMD="$c"
        break
    fi
done

if [ -z "$PYCMD" ]; then
    echo "No encuentro Python 3.14 o superior (el de macOS es mas antiguo)."
    echo "Instalalo con:  brew install python@3.14   (o desde https://www.python.org/downloads/macos/)"
    echo "y vuelve a abrir este fichero."
else
    "$PYCMD" scripts/prueba_global.py "$@"
fi
echo
read -r -p "Pulsa Enter para cerrar..." _
