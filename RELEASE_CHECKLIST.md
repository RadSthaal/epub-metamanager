# Public Release Checklist (`v1.0.0-beta.1`)

Tracking checklist for the first public beta release of **EPUB MetaManager** (`v1.0.0-beta.1`, commit `27ab6a8`).

## 1. Owner Decisions & Legal Readiness

- [x] **Final public product name approved** — **EPUB MetaManager** (`APP_ID=epub-metamanager`, `APP_ARTIFACT_NAME=EPUB-MetaManager`, `CONFIG_DIR_NAME=EPUBMetaManager`, `MACOS_BUNDLE_ID=io.github.radsthaal.epubmetamanager` in `app_info.py`; safe migration from legacy `EPUBMetadataEditor`).
- [x] **Public version number decided** — `1.0.0-beta.1` in `app_info.py`.
- [x] **Project license finalized** — MIT License (`Copyright (c) 2026 RadSthaal`) configured in `LICENSE`, `app_info.py`, `README.md`, About dialog, and release packages.
- [x] **GitHub repository URL set** — `https://github.com/RadSthaal/epub-metamanager` in `app_info.py`.
- [x] **Logo updated & regenerated** — updated edge-to-edge `icon.png` regenerated across Windows ICO, Linux PNG, macOS ICNS, and `assets/social_preview.png`.
- [x] **Social-preview image regenerated** — `assets/social_preview.png` generated for **EPUB MetaManager**.
- [x] **Provider terms reviewed** — `docs/PROVIDER_TERMS.md` updated for RAM-only session caching and Google APIs ToS §5(e) compliance.
- [x] **Git author identity configured** — `RadSthaal` with GitHub noreply email configured locally.

## 2. Repository Privacy & Hygiene Verification

- [x] Confirmed **zero** commercial EPUB/PDF files (including `tests/fixtures/real.epub`) are tracked in Git (`git ls-files '*.epub' '*.pdf'`).
- [x] Confirmed **zero** credentials, API keys, tokens, `settings.json`, `credentials.enc`, `credentials.json`, or `metadata_cache.db` are tracked in Git.
- [x] Confirmed screenshots in `assets/screenshots/` contain only synthetic demo books and synthetic covers.
- [x] Verified working tree and Git history contain no personal paths or secrets prior to making the repository public.

## 3. Code Quality, Security & Testing

- [x] Full automated test suite passes (`pytest -v tests` — 97 passed locally; 95 passed, 2 private-book tests skipped in public CI run `49305703376`).
- [x] Dependency vulnerability audit passes (`pip-audit` — 0 known vulnerabilities on `27ab6a8`) and `packaging/sbom.cdx.json` is up to date.
- [x] `README.md`, `QUALITY_ASSURANCE.md`, `ROADMAP.md`, `PRIVACY.md`, `SECURITY.md`, `THIRD_PARTY_NOTICES.md`, `CHANGELOG.md`, and `DEVELOPMENT_STATUS.md` are accurate and consistent with `app_info.py`.

## 4. Cross-Platform Build & Verification

- [x] **Windows x64:** PyInstaller build succeeded, `EPUB MetaManager.exe` verified interactively on Windows 11 x64 (icon, startup layout, EPUB/PDF editing, Content Cleanup, backups, themes, release `.zip` allowlist).
- [x] **Linux x64 (CI & headless verification):** Release workflow (`49313800136`) built portable `.tar.gz` cleanly; independent headless Linux (Python 3.13 + Xvfb) verification passed 94 tests including Treeview row heights and 8-book EPUB integration. *(Full interactive desktop verification of the packaged Linux binary remains pending — see [QUALITY_ASSURANCE.md](QUALITY_ASSURANCE.md).)*
- [x] **macOS arm64 / x64 (CI build):** Release workflow (`49313800136`) built portable `.zip` archives (preserving `.app` symlinks and executable permissions) on `macos-15` (`arm64`) and `macos-15-intel` (`x64`); Gatekeeper instructions documented for unsigned builds. *(Full interactive desktop verification on native macOS remains pending — see [QUALITY_ASSURANCE.md](QUALITY_ASSURANCE.md).)*
- [x] Verified `SHA256SUMS.txt` matches every uploaded release asset.

## 5. GitHub Release Publication

- [x] Repository visibility changed to **Public**.
- [x] Annotated tag `v1.0.0-beta.1` pushed at commit `27ab6a8` and release workflow (`49313800136`) completed.
- [x] Prerelease **EPUB MetaManager v1.0.0-beta.1** reviewed and published by the project owner.
