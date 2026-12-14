#!/usr/bin/env bash
# Build macOS .app bundle + optional signed/notarized .dmg (run natively on macOS arm64 or x64)
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
ARCH="$(uname -m)"
PLAT="macOS-arm64"
[ "$ARCH" = "x86_64" ] && PLAT="macOS-x64"
[ -x "$ROOT/.venv/bin/python" ] || bash "$ROOT/packaging/setup_venv.sh"
export PIP_CACHE_DIR="$ROOT/.dev_cache/pip"
export PYINSTALLER_CONFIG_DIR="$ROOT/.dev_cache/pyinstaller"
mkdir -p "$PYINSTALLER_CONFIG_DIR" "$ROOT/release"
"$ROOT/.venv/bin/python" -m pip install pyinstaller
cd "$ROOT"

APP_NAME="$("$ROOT/.venv/bin/python" -c 'import app_info; print(app_info.APP_NAME)')"
APP_ART="$("$ROOT/.venv/bin/python" -c 'import app_info; print(app_info.APP_ARTIFACT_NAME)')"
APP_VER="$("$ROOT/.venv/bin/python" -c 'import app_info; print(app_info.APP_VERSION)')"

"$ROOT/.venv/bin/python" -m PyInstaller --noconfirm --clean --workpath "$ROOT/build" --distpath "$ROOT/dist" "$ROOT/packaging/epub_metadata_editor.spec"

APP_BUNDLE="$ROOT/dist/${APP_NAME}.app"
# Optional Apple Developer signing (set CODESIGN_IDENTITY env var in CI/local shell; never commit secrets)
if [ -n "${CODESIGN_IDENTITY:-}" ]; then
  codesign --deep --force --options runtime --timestamp --sign "$CODESIGN_IDENTITY" "$APP_BUNDLE"
fi

"$ROOT/.venv/bin/python" "$ROOT/packaging/package_release.py" --platform "$PLAT"

# Create DMG image if hdiutil is available
if command -v hdiutil >/dev/null 2>&1; then
  DMG_STAGE="$ROOT/build/dmg_stage"
  rm -rf "$DMG_STAGE"
  mkdir -p "$DMG_STAGE"
  cp -R "$APP_BUNDLE" "$DMG_STAGE/"
  ln -s /Applications "$DMG_STAGE/Applications"
  OUT_DMG="$ROOT/release/${APP_ART}-${APP_VER}-${PLAT}.dmg"
  rm -f "$OUT_DMG"
  hdiutil create -volname "$APP_NAME" -srcfolder "$DMG_STAGE" -ov -format UDZO "$OUT_DMG"
  if [ -n "${CODESIGN_IDENTITY:-}" ]; then
    codesign --force --timestamp --sign "$CODESIGN_IDENTITY" "$OUT_DMG"
  fi
  if [ -n "${NOTARY_PROFILE:-}" ]; then
    xcrun notarytool submit "$OUT_DMG" --keychain-profile "$NOTARY_PROFILE" --wait
    xcrun stapler staple "$OUT_DMG"
  fi
  shasum -a 256 "$OUT_DMG" > "${OUT_DMG}.sha256"
  echo "DMG created: $OUT_DMG"
fi
