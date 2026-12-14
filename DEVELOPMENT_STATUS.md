# EPUB MetaManager 1.0.0-beta.1 — Development & Release Status

- **Product**: **EPUB MetaManager** (`epub-metamanager`) — public repository `https://github.com/RadSthaal/epub-metamanager`
- **Version**: `1.0.0-beta.1` (Published public beta prerelease at [v1.0.0-beta.1](https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-beta.1), commit `27ab6a8`)
- **License**: MIT License (`Copyright (c) 2026 RadSthaal`)
- **Automated Test Suite**: **97 passed, 0 failed** locally (`pytest -v tests`); **95 passed, 2 skipped** in public GitHub Actions CI where privately supplied commercial EPUB fixtures are absent. See [QUALITY_ASSURANCE.md](QUALITY_ASSURANCE.md) for the full test breakdown.
- **Provider Caching**: Unified RAM-only session cache (`cache.py`) respecting RFC 9111 HTTP cache directives (`Cache-Control`, `Age`, `Date`, `Expires`) with conservative Google Books handling, per-credential key isolation, and safe removal of obsolete disk cache files on startup.
- **Release Packaging Workflow (`.github/workflows/release.yml`, `packaging/package_release.py`)**: Published portable archives (`Windows-x64.zip`, `Linux-x64.tar.gz`, `macOS-arm64.zip` on `macos-15`, `macOS-x64.zip` on `macos-15-intel`) plus per-asset `.sha256` sidecars and `SHA256SUMS.txt` (release workflow run `49313800136`, 6/6 jobs passed).
- **Dependency Audit (`pip-audit`)**: **0 known vulnerabilities** on release commit `27ab6a8`; CycloneDX SBOM at `packaging/sbom.cdx.json`.
- **Platforms Verified**:
  - **Windows 11 x64**: Automated tests, packaged binary build, and interactive desktop verification completed.
  - **Linux x64 & macOS (arm64 / x64)**: Automated CI tests (run `49305703376`, 5/5 passed) and packaged binary builds completed; independent headless Linux (Xvfb) verification completed on source; full native interactive desktop verification of packaged Linux and macOS binaries remains pending.
- **Publication Status**: Repository is **PUBLIC** and `v1.0.0-beta.1` is published as a prerelease. See [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md), [QUALITY_ASSURANCE.md](QUALITY_ASSURANCE.md), and [ROADMAP.md](ROADMAP.md).
