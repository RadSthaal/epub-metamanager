#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
    PY="$SCRIPT_DIR/.venv/bin/python"
else
    PY="$(command -v python3 || command -v python || true)"
fi
if [ -z "${PY:-}" ]; then
    echo "Error: Python 3.11+ not found. Install Python 3 or run packaging/setup_venv.sh." >&2
    exit 1
fi
if ! "$PY" -c "import tkinter, lxml, PIL, cryptography, pypdf" 2>/dev/null; then
    echo "Missing dependencies (tkinter, lxml, Pillow, cryptography, pypdf)." >&2
    echo "Create a local venv with: bash \"$SCRIPT_DIR/packaging/setup_venv.sh\"" >&2
    echo "On Debian/Ubuntu you may also need: sudo apt install python3-tk" >&2
    exit 1
fi
exec "$PY" "$SCRIPT_DIR/main.py" "$@"
