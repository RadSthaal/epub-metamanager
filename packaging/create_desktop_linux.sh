#!/usr/bin/env bash
# OPTIONAL user-run script to install a per-user Linux .desktop launcher (~/.local/share/applications).
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
EXE="$ROOT/dist/EPUB MetaManager/EPUB MetaManager"
EXEC_CMD="$EXE"
[ -x "$EXE" ] || EXEC_CMD="$ROOT/start.sh"
ICON="$ROOT/assets/app_icon.png"
DEST="$HOME/.local/share/applications/epub-metamanager.desktop"
mkdir -p "$(dirname "$DEST")"
cat > "$DEST" <<EOF
[Desktop Entry]
Type=Application
Name=EPUB MetaManager
Comment=Lightweight offline EPUB 2/3 metadata editor
Exec="$EXEC_CMD" %F
Icon=$ICON
Terminal=false
Categories=Utility;Office;
EOF
echo "Created desktop launcher: $DEST"
