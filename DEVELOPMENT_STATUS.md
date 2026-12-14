# EPUB MetaManager 1.0.0-beta.1 — Development & Pre-Release Status

- **Product**: **EPUB MetaManager** (`epub-metamanager`) — private repository `https://github.com/RadSthaal/epub-metamanager`
- **Version**: `1.0.0-beta.1` (First Public Beta Candidate — feature-frozen)
- **License**: MIT License (`Copyright (c) 2026 RadSthaal`)
- **Automated Test Suite**: **96 passed, 0 failed** (`pytest -v tests` — includes 2 PDF regression tests for namespace-aware XMP prefixes/corrupt-XMP guard and explicit PDF date clearing)
- **Independent Linux Verification**: 92 passed / 2 skipped in clean public-style Xvfb run + 2/2 private EPUB integration tests passed in separate run (94/94 prior baseline verified; +2 PDF regression tests added since)
- **Release Packaging Workflow (`.github/workflows/release.yml`, `packaging/package_release.py`)**: Builds portable archives (`Windows-x64.zip`, `Linux-x64.tar.gz`, `macOS-arm64.zip` on `macos-15`, `macOS-x64.zip` on `macos-15-intel`) with runner architecture verification, macOS `.app` symlink & POSIX mode preservation, and fail-fast `SHA256SUMS.txt` generation.
- **Dependency Audit (`pip-audit`)**: **0 known vulnerabilities**; CycloneDX SBOM at `packaging/sbom.cdx.json` (`tkinterdnd2` removed)
- **Windows x64 Standalone Release**: `release/EPUB-MetaManager-1.0.0-beta.1-Windows-x64.zip`
- **Platforms Verified Locally**: Windows 11 x64 (Python 3.13.17, Tcl/Tk 8.6, PyInstaller 6.22.3 — standard Tkinter without `tkinterdnd2`)
- **Cross-Platform CI**: Verified via GitHub Actions (`.github/workflows/ci.yml`) across Ubuntu, Windows, and macOS.
- **Owner Decisions Pending Before Public Launch**: See `RELEASE_CHECKLIST.md`.
