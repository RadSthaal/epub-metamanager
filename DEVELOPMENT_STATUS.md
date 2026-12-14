# EPUB MetaManager 1.0.0-beta.1 — Development & Release Candidate Status

- **Product**: **EPUB MetaManager** (`epub-metamanager`) — private repository `https://github.com/RadSthaal/epub-metamanager`
- **Version**: `1.0.0-beta.1` (Private Release Candidate — awaiting owner manual verification of Content Cleanup before publication)
- **License**: MIT License (`Copyright (c) 2026 RadSthaal`)
- **Automated Test Suite**: **97 passed, 0 failed** (`pytest -v tests` — includes GUI Content Cleanup workflow + error reporting tests, RAM-only RFC 9111 session cache tests, legacy persistent-cache migration tests, and PDF XMP/date regression tests)
- **Provider Caching**: Unified RAM-only session cache (`cache.py`) respecting RFC 9111 HTTP cache directives (`Cache-Control`, `Age`, `Date`, `Expires`) with conservative Google Books handling, per-credential key isolation, and safe removal of obsolete disk cache files on startup.
- **Release Packaging Workflow (`.github/workflows/release.yml`, `packaging/package_release.py`)**: Builds portable archives (`Windows-x64.zip`, `Linux-x64.tar.gz`, `macOS-arm64.zip` on `macos-15`, `macOS-x64.zip` on `macos-15-intel`) with SHA-pinned Node 24-compatible GitHub Actions, runner architecture verification, macOS `.app` symlink & POSIX mode preservation, and fail-fast `SHA256SUMS.txt` generation.
- **Dependency Audit (`pip-audit`)**: **0 known vulnerabilities**; CycloneDX SBOM at `packaging/sbom.cdx.json` (`tkinterdnd2` removed)
- **Platforms Verified Locally**: Windows 11 x64 (Python 3.13.17, Tcl/Tk 8.6, PyInstaller 6.22.3)
- **Cross-Platform CI**: Verified via GitHub Actions (`.github/workflows/ci.yml`) across Ubuntu, Windows, and macOS (Python 3.11 and 3.13).
- **Publication Status**: Repository remains **PRIVATE**. No release tag or GitHub Release has been created. See `RELEASE_CHECKLIST.md`.
