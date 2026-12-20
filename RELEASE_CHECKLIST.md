# Release Checklist (`v1.0.0-beta.5`)

Verification checklist for **EPUB MetaManager** `v1.0.0-beta.5` — Native Validation, Metadata Normalization & Reliability (local release candidate pending independent review and explicit owner approval).

## 1. Version, Identity & Licensing Compliance

- [x] Product identity centralized in `app_info.py` (`EPUB MetaManager`, `APP_VERSION = '1.0.0-beta.5'`, `MIT License`, `Copyright (c) 2026 RadSthaal`).
- [x] SemVer comparison verifies `1.0.0-beta.5` > `1.0.0-beta.4` > `1.0.0-beta.3` > `1.0.0-beta.2` > `1.0.0-beta.1`.
- [x] Mandatory licensing audit completed: zero GPL/AGPL/LGPL runtime dependencies; FictionBook genre vocabulary accurately documented as `BSD-2-Clause` (`LICENSES/BSD-2-Clause-FictionBook.txt`); Anansi ComicInfo v2.0 documented as `MIT` (`LICENSES/MIT-Anansi-ComicInfo.txt`); `LICENSES/` directory bundled into PyInstaller builds and release archives.
- [x] Existing `v1.0.0-beta.1`, `v1.0.0-beta.2`, and unpublished draft `v1.0.0-beta.3` tags/releases remain untouched; `integration/beta4-astra` branch (`5ac31c2`) preserved untouched.

## 2. Privacy, Hygiene & Reference Safety

- [x] Zero commercial books, corpus files, private reports, or reference archives tracked in Git or included in review/release archives.
- [x] `.epubcheck_reports/` remains gitignored and excluded; external corpus (`EPUB-MetaManager-RealWorld-Corpus`) kept strictly read-only (`1,291/1,291` SHA-256 unchanged).
- [x] Zero credentials, API keys, tokens, `settings.json`, `credentials.enc`, `credentials.json`, `metadata_cache.db`, or `.epub-metamanager.lock` tracked in Git or allowed in release archives.
- [x] All `assets/screenshots/` (including `validate_documents.png`, `normalize_metadata.png`, `collection_consistency.png`) use synthetic placeholder books and synthetic covers only.

## 3. Integration, Audits & Cross-Platform Testing

- [x] Native Document Audit (`0.4.1`) integrated directly via Python API (`native_validation.py`, **Tools → Validate Documents…**) with distinct `native.*` / `epubcheck.*` namespaces, cancellation, stale-callback guards, and explicit `unsupported` PDF handling.
- [x] Metadata Normalizer (`0.2.1`) and Collection Consistency Analysis integrated (`normalization.py`, **Tools → Normalize Metadata…**, **Tools → Collection Consistency Analysis…**) with detached read-only `GenreCatalog` snapshots, staged-only application, undo/redo, and shared `persistence.py`/`mutations.py` transaction safety.
- [x] Windows 11 x64 (`Python 3.13.17`) full regression suite passes (`399 passed, 0 failed, 2 skipped` with built `v1.0.0-beta.5` EXE, `EPUBCHECK_JAR`, pinned official `FB2_SCHEMA` & `COMIC_SCHEMA`, plus independent `pikepdf`/`reportlab` QA validation).
- [x] Ubuntu 26.04.1 LTS WSL2 / WSLg verification completed (Xvfb full suite, High-DPI `1024×768 @ 144 DPI` five-dialog audit, WSLg `--gui-smoke-test`, local Linux PyInstaller build + ELF ABI scan + `LICENSES/` check + `test_28_extracted_package`).
- [x] Full 1,291-document real-world corpus audit (`T4`/`T3`) completed (`895/895` eligible supported passed, `391/391` unsupported refused, `0` failures, `0` new EPUBCheck regressions, `1,291/1,291` SHA-256 unchanged).
- [x] Private 303-book EPUBCheck `v5.4.0` compatibility audit (`T5`) re-verified (`302/302` passed, `0` new regressions, `303/303` SHA-256 unchanged).
- [x] `pip-audit` reports `0` known vulnerabilities; `packaging/sbom.cdx.json` regenerated; CodeQL Alert #1 & #2 remediations intact.
- [ ] Local branch reviewed, merged/pushed to `origin/main` after explicit owner approval, and all GitHub Actions CI + CodeQL jobs pass on `main`.

## 4. Official Cross-Platform Packaging & Release (Deferred Pending Approval)

- [ ] Annotated tag `v1.0.0-beta.5` pushed to trigger `.github/workflows/release.yml` (after explicit owner approval).
- [ ] All four official portable archives built and smoke-tested (`Windows-x64.zip`, `Linux-x64.tar.gz` on `ubuntu-22.04` enforcing `GLIBC <= 2.35` and no bundled `libstdc++.so.6`, `macOS-arm64.zip`, `macOS-x64.zip`) with `SHA256SUMS.txt`, standalone `sbom.cdx.json`, and GitHub Artifact Attestations.
- [ ] Native bare-metal Linux and macOS interactive desktop testing and VirusTotal verification completed prior to public release publication.
