# EPUB MetaManager 1.0.0-beta.2 — Release & Verification Status

- **Product**: **EPUB MetaManager** (`epub-metamanager`) — `https://github.com/RadSthaal/epub-metamanager`
- **Version**: `1.0.0-beta.2` (Beta prerelease)
- **License**: MIT License (`Copyright (c) 2026 RadSthaal`)
- **Automated Test Suite**: **107 tests** across 11 modules (`pytest -v tests`; 105 executed and 2 skipped in public CI where private EPUB fixtures are absent). See [QUALITY_ASSURANCE.md](QUALITY_ASSURANCE.md).
- **Real-World EPUB Compatibility Audit**: Verified against 303 discovered EPUB files (302 DRM-free EPUB 2/3 files tested, 1 invalid archive missing `META-INF/container.xml` safely refused) using W3C EPUBCheck `v5.4.0` on commit `7cbfbb6`: **302/302 passed**, **604/604** metadata round-trips, **299/299** cover replacements, **302/302** byte-identical backup restorations, **0** newly introduced EPUBCheck errors or warnings, and **303/303** original files verified unchanged via SHA-256.
- **Dependency Reproducibility & Audit**: Direct and transitive versions pinned in `requirements-constraints.txt` for CI and release builds (`requirements.txt` and `requirements-dev.txt` preserve source-install compatibility ranges); `pip-audit` reports **0 known vulnerabilities**; CycloneDX SBOM at `packaging/sbom.cdx.json`.
- **Release Packaging Workflow (`.github/workflows/release.yml`, `packaging/package_release.py`)**: Builds portable archives (`Windows-x64.zip`, `Linux-x64.tar.gz`, `macOS-arm64.zip` on `macos-15`, `macOS-x64.zip` on `macos-15-intel`) with `.sha256` sidecars and combined `SHA256SUMS.txt`.
- **Platform Verification Summary**:
  - **Windows x64**: Automated CI tests, packaged binary build/smoke test, and interactive desktop verification completed.
  - **Linux x64 & macOS (`arm64` / `x64`)**: Automated CI tests and packaged binary builds/smoke tests pass; full native interactive desktop verification of packaged binaries remains pending.
