# Release Checklist (`v1.0.0-rc.1`)

Verification checklist for **EPUB MetaManager** `v1.0.0-rc.1` — Integrated Document Workspace (draft prerelease).

## 1. Version, Identity & Licensing Compliance

- [x] Product identity centralized in `app_info.py` (`EPUB MetaManager`, `APP_VERSION = '1.0.0-rc.1'`, `MIT License`, `Copyright (c) 2026 RadSthaal`).
- [x] SemVer comparison verifies `1.0.0-rc.1` > `1.0.0-beta.5` > `1.0.0-beta.4` > `1.0.0-beta.3` > `1.0.0-beta.2` > `1.0.0-beta.1`.
- [x] CycloneDX 1.5 SBOM updated (`packaging/sbom.cdx.json`, per-platform SBOMs generated in release workflow).
- [x] Required licenses bundled (`LICENSE`, `LICENSES/`, `PRIVACY.md`, `THIRD_PARTY_NOTICES.md`); zero GPL/AGPL/LGPL runtime dependencies.
- [x] Platform runtime icon allowlist enabled in `packaging/epub_metadata_editor.spec` (excludes screenshots, social preview, and cross-platform icons).
- [x] Existing public release tags (`v1.0.0-beta.1`, `v1.0.0-beta.2`, `v1.0.0-beta.3`, `v1.0.0-beta.5`) remain untouched.

## 2. Privacy, Hygiene & Security

- [x] Zero commercial books, external test files, private reports, or reference archives tracked in Git or included in release archives.
- [x] Zero credentials, API keys, tokens, `settings.json`, `credentials.enc`, `credentials.json`, `metadata_cache.db`, or `.epub-metamanager.lock` tracked in Git or allowed in release archives.
- [x] `0` open CodeQL alerts (Python & GitHub Actions).
- [x] Upstream Pillow `13.0.0` advisory `CVE-2026-137940` (`GHSA-rr9w-vmjp-9cg9`, `PIL.ImageMath`) verified unreachable across application code (including `image_optimizer.py` and `epub_appearance/`) and runtime dependencies; Dependabot tracking alerts remain open and CI retains the narrowly scoped `--ignore-vuln CVE-2026-137940` exception pending an upstream PyPI fix.

## 3. Automated & Official Verification

- [x] Local full regression suites pass (`750 passed, 8 skipped, 0 failed` Windows 11 / Python 3.13.17 incl. real official EPUBCheck `v5.4.0`; `745 passed, 13 skipped, 0 failed` Ubuntu WSL2 / Python 3.14.4 under Xvfb).
- [x] All 6 GitHub Actions CI matrix jobs (Ubuntu 24.04 Python 3.11/3.13 incl. `pip-audit` & synthetic EPUBCheck `v5.4.0`, Ubuntu 22.04 Python 3.13 incl. `libarchive.ctypes` & GUI smoke test, Windows Python 3.11/3.13, macOS Python 3.13) and both CodeQL jobs pass.
- [ ] Official `v1.0.0-rc.1` draft prerelease built via `.github/workflows/release.yml` across `Windows-x64`, `Linux-x64` (`GLIBC <= 2.35`), `macOS-arm64`, and `macOS-x64` with `SHA256SUMS.txt`, per-platform SBOMs, and GitHub Artifact Attestations.
- [ ] Owner practical testing (Windows & physical PocketBook/e-reader) completed before publishing.
- [ ] Final publication approval by project owner.
