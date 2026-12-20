#!/usr/bin/env bash
# Build Linux x64 standalone distribution (.tar.gz + optional AppImage via appimagetool)
# Run natively on Linux x64.
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
[ -x "$ROOT/.venv/bin/python" ] || bash "$ROOT/packaging/setup_venv.sh"
export PIP_CACHE_DIR="$ROOT/.dev_cache/pip"
export PYINSTALLER_CONFIG_DIR="$ROOT/.dev_cache/pyinstaller"
mkdir -p "$PYINSTALLER_CONFIG_DIR" "$ROOT/release"
"$ROOT/.venv/bin/python" -m pip install pyinstaller
cd "$ROOT"

APP_NAME="$("$ROOT/.venv/bin/python" -c 'import app_info; print(app_info.APP_NAME)')"
APP_ID="$("$ROOT/.venv/bin/python" -c 'import app_info; print(app_info.APP_ID)')"
APP_ART="$("$ROOT/.venv/bin/python" -c 'import app_info; print(app_info.APP_ARTIFACT_NAME)')"
APP_VER="$("$ROOT/.venv/bin/python" -c 'import app_info; print(app_info.APP_VERSION)')"

"$ROOT/.venv/bin/python" -m PyInstaller --noconfirm --clean --workpath "$ROOT/build" --distpath "$ROOT/dist" "$ROOT/packaging/epub_metadata_editor.spec"
"$ROOT/.venv/bin/python" "$ROOT/tools/check_linux_abi.py" "$ROOT/dist/$APP_NAME"
"$ROOT/.venv/bin/python" "$ROOT/packaging/package_release.py" --platform Linux-x64

# Assemble AppDir and build AppImage if appimagetool is available
APPDIR="$ROOT/build/${APP_ART}.AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"
cp -a "$ROOT/dist/$APP_NAME" "$APPDIR/usr/bin/app"
cp "$ROOT/assets/app_icon.png" "$APPDIR/${APP_ID}.png"
cp "$ROOT/assets/app_icon.png" "$APPDIR/usr/share/icons/hicolor/256x256/apps/${APP_ID}.png"

cat > "$APPDIR/${APP_ID}.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=${APP_NAME}
Comment=Lightweight offline-first EPUB and PDF metadata editor
Exec=AppRun %F
Icon=${APP_ID}
Terminal=false
Categories=Office;Utility;
MimeType=application/epub+zip;application/pdf;
EOF
cp "$APPDIR/${APP_ID}.desktop" "$APPDIR/usr/share/applications/${APP_ID}.desktop"

cat > "$APPDIR/AppRun" <<EOF
#!/usr/bin/env bash
HERE="\$(dirname "\$(readlink -f "\$0")")"
exec "\$HERE/usr/bin/app/${APP_NAME}" "\$@"
EOF
chmod +x "$APPDIR/AppRun"

if command -v appimagetool >/dev/null 2>&1; then
  OUT_AI="$ROOT/release/${APP_ART}-${APP_VER}-Linux-x86_64.AppImage"
  ARCH=x86_64 appimagetool "$APPDIR" "$OUT_AI"
  sha256sum "$OUT_AI" > "${OUT_AI}.sha256"
  echo "AppImage created: $OUT_AI"
else
  echo "Note: appimagetool not found on PATH; .tar.gz package created and AppDir staged at $APPDIR."
fi
