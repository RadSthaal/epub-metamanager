# Public Release Checklist

Use this checklist before tagging and publishing a public GitHub release. Items marked **Owner Decision Required** must be explicitly completed by the project owner.

## 1. Owner Decisions & Legal Readiness (Required Before Public Release)

- [x] **Final public product name approved** — **EPUB MetaManager** (`APP_ID=epub-metamanager`, `APP_ARTIFACT_NAME=EPUB-MetaManager`, `CONFIG_DIR_NAME=EPUBMetaManager`, `MACOS_BUNDLE_ID=io.github.radsthaal.epubmetamanager` in `app_info.py`; safe migration from legacy `EPUBMetadataEditor`).
- [x] **Public version number decided** — `1.0.0-beta.1` in `app_info.py`.
- [x] **Project license finalized** — MIT License (`Copyright (c) 2026 RadSthaal`) configured in `LICENSE`, `app_info.py`, `README.md`, About dialog, and release packages.
- [x] **GitHub repository URL set** — `https://github.com/RadSthaal/epub-metamanager` in `app_info.py`.
- [x] **Logo updated & regenerated** — updated edge-to-edge `icon.png` regenerated across Windows ICO, Linux PNG, macOS ICNS, and `assets/social_preview.png`.
- [x] **Social-preview image regenerated** — `assets/social_preview.png` generated for **EPUB MetaManager**.
- [ ] **Provider terms reviewed** (`docs/PROVIDER_TERMS.md` — Open Library, Hardcover, Google Books).
- [x] **Git author identity configured** — `RadSthaal` with GitHub noreply email configured locally.

## 2. Repository Privacy & Hygiene Verification

- [ ] Confirm **zero** commercial EPUB/PDF files (including `tests/fixtures/real.epub`) are tracked in Git (`git ls-files '*.epub' '*.pdf'`).
- [ ] Confirm **zero** credentials, API keys, tokens, `settings.json`, `credentials.enc`, `credentials.json`, or `metadata_cache.db` are tracked in Git.
- [ ] Confirm screenshots in `assets/screenshots/` contain only synthetic demo books and synthetic covers.
- [ ] Run secret scan across working tree and Git history before first push.

## 3. Code Quality, Security & Testing

- [ ] Full automated test suite passes (`pytest -v tests`).
- [ ] Dependency vulnerability audit passes (`pip-audit`) and `packaging/sbom.cdx.json` is up to date.
- [ ] `PRIVACY.md`, `SECURITY.md`, `THIRD_PARTY_NOTICES.md`, `CHANGELOG.md`, and `README.md` are accurate and consistent with `app_info.py`.

## 4. Cross-Platform Build & Smoke Verification

- [ ] **Windows x64:** PyInstaller build succeeds, `EPUB MetaManager.exe` launches cleanly with custom icon in Explorer, title bar, taskbar, and Alt+Tab, book-list panel opens at ~30% width, EPUB + PDF Add Files/Add Folder/edit/save/backup/restore work, dark/light themes consistent, portable mode works, release `.zip` passes allowlist check.
- [ ] **Linux x64 (GitHub Actions / native Linux host):** CI + release workflow builds portable `.tar.gz` cleanly; binary launches on a real desktop/Xvfb, Treeview row heights verified with enlarged fonts, light/dark switching verified.
- [ ] **macOS arm64 / x64 (GitHub Actions / native macOS host):** Release workflow builds portable `.zip` (preserving `.app` symlinks and executable permissions) on `macos-15` (`arm64`) and `macos-15-intel` (`x64`); launches cleanly on macOS (signed/notarized if Developer ID configured, or Gatekeeper instructions documented if unsigned).
- [ ] Verify `SHA256SUMS.txt` matches every uploaded release asset.

## 5. GitHub Release Publication

- [ ] Push release tag `v1.0.0-beta.1` to trigger `.github/workflows/release.yml` (creates a **draft** prerelease).
- [ ] Review draft release notes, attached binaries, SBOM, and `SHA256SUMS.txt` on GitHub.
- [ ] Publish the release manually once verified.
