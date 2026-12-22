# Release Checklist (`v1.0.0-beta.5`)

Verification checklist for **EPUB MetaManager** `v1.0.0-beta.5` — Validation, Normalization & Reliability (published as a public prerelease on `2026-12-22`).

## 1. Version, Identity & Licensing Compliance

- [x] Product identity centralized in `app_info.py` (`EPUB MetaManager`, `APP_VERSION = '1.0.0-beta.5'`, `MIT License`, `Copyright (c) 2026 RadSthaal`).
- [x] SemVer comparison verifies `1.0.0-beta.5` > `1.0.0-beta.4` > `1.0.0-beta.3` > `1.0.0-beta.2` > `1.0.0-beta.1`.
- [x] Mandatory licensing verification completed: zero GPL/AGPL/LGPL runtime dependencies; FictionBook genre vocabulary accurately documented as `BSD-2-Clause` (`LICENSES/BSD-2-Clause-FictionBook.txt`); Anansi ComicInfo v2.0 documented as `MIT` (`LICENSES/MIT-Anansi-ComicInfo.txt`); `LICENSES/` directory bundled into PyInstaller builds and release archives.
- [x] Existing `v1.0.0-beta.1`, `v1.0.0-beta.2`, and draft `v1.0.0-beta.3` tags and releases remain untouched.

## 2. Privacy, Hygiene & Reference Safety

- [x] Zero commercial books, external test files, private reports, or reference archives tracked in Git or included in release archives.
- [x] Local report directories remain gitignored and excluded; external test collections kept strictly read-only with original SHA-256 checksums verified unchanged.
- [x] Zero credentials, API keys, tokens, `settings.json`, `credentials.enc`, `credentials.json`, `metadata_cache.db`, or `.epub-metamanager.lock` tracked in Git or allowed in release archives.
- [x] All `assets/screenshots/` (including `validate_documents.png`, `normalize_metadata.png`, `collection_consistency.png`) use synthetic placeholder books and synthetic covers only.

## 3. Integration, Verification & Cross-Platform Testing

- [x] Native Document Audit (`0.4.1`) integrated directly via Python API (`native_validation.py`, **Tools → Validate Documents…**) with distinct `native.*` / `epubcheck.*` namespaces, cancellation, stale-callback guards, and explicit `unsupported` PDF handling.
- [x] Metadata Normalizer (`0.2.1`) and Collection Consistency Analysis integrated (`normalization.py`, **Tools → Normalize Metadata…**, **Tools → Collection Consistency Analysis…**) with detached read-only `GenreCatalog` snapshots, staged-only application, undo/redo, and shared `persistence.py`/`mutations.py` transaction safety.
- [x] Windows 11 x64 (`Python 3.13.17`) full regression suite passes (`504 passed, 0 failed, 2 skipped` across `36` modules with built `v1.0.0-beta.5` EXE, `EPUBCHECK_JAR`, pinned official `FB2_SCHEMA` & `COMIC_SCHEMA`, plus independent `pikepdf`/`reportlab` validation).
- [x] Ubuntu 26.04.1 LTS WSL2 / WSLg verification completed (`500 passed, 0 failed, 6 skipped` under Xvfb, High-DPI `1024×768 @ 144 DPI` main-window and five-dialog checks `36 passed, 1 skipped`, WSLg `--gui-smoke-test`, and official `Linux-x64` package ABI + Xvfb/WSLg smoke verification).
- [x] Multi-format compatibility verification (`1,291` documents, fail-closed exit code `0`) completed (`895/895` eligible supported passed, `571/571` pixel-verified covers, `796/796` post-edit external checks executed, `391/391` unsupported refused, `5` expected policy refusals, `0` unexpected failures, `0` new EPUBCheck regressions, `14/14` exercised normalization idempotence + `881` no-op, `1,291/1,291` SHA-256 unchanged).
- [x] EPUBCheck `v5.4.0` compatibility verification (`303` EPUBs, fail-closed exit code `0`) passed (`302/302` passed, `604/604` round-trips, `299/299` pixel-verified covers, `0` new regressions, `303/303` SHA-256 unchanged).
- [x] Security & SBOM verification: `0` open CodeQL alerts; opaque session-only credential cache scoping intact; platform-specific CycloneDX 1.5 SBOMs generated with SPDX licenses and role separation; unpatched upstream Pillow `13.0.0` `CVE-2026-137940` (`PIL.ImageMath`) verified unreachable, tracked with open Dependabot alerts and documented temporary scoped `pip-audit` exception in `SECURITY.md`.
- [x] All 5 GitHub Actions CI matrix jobs (including official EPUBCheck synthetic validation) and both CodeQL jobs pass on `main`.

## 4. Official Cross-Platform Packaging & Release

- [x] Annotated tag `v1.0.0-beta.5` built all four official portable archives via `.github/workflows/release.yml` (`Windows-x64.zip`, `Linux-x64.tar.gz` on `ubuntu-22.04` enforcing `GLIBC <= 2.35` and no bundled `libstdc++.so.6`, `macOS-arm64.zip`, `macOS-x64.zip`) with `SHA256SUMS.txt`, platform CycloneDX 1.5 SBOMs, and verified GitHub Artifact Attestations.
- [x] Extracted official `Windows-x64.zip` (native Windows 11) and `Linux-x64.tar.gz` (`check_linux_abi.py`: 109 ELFs, `GLIBC <= 2.35`, Xvfb + WSLg) passed `--version` and `--gui-smoke-test`.
- [x] `v1.0.0-beta.5` published as a public GitHub prerelease (`2026-12-22`) with all four portable archives, `SHA256SUMS.txt`, per-archive `.sha256` sidecars, platform CycloneDX 1.5 SBOMs, and GitHub Artifact Attestations.
- [ ] Ongoing post-release verification: native bare-metal Linux (Ubuntu 22.04 / Debian / Fedora) and native macOS (`arm64` / `x64`) interactive desktop verification.
