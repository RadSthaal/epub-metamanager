# Release Checklist (`v1.0.0-beta.4`)

Verification checklist for **EPUB MetaManager** `v1.0.0-beta.4` — Integrity & Reliability (local release candidate pending independent review and owner approval).

## 1. Version, Identity & Legal

- [x] Product identity centralized in `app_info.py` (`EPUB MetaManager`, `APP_VERSION = '1.0.0-beta.4'`, `MIT License`, `Copyright (c) 2026 RadSthaal`).
- [x] SemVer comparison verifies `1.0.0-beta.4` > `1.0.0-beta.3` > `1.0.0-beta.2` > `1.0.0-beta.1`.
- [x] MIT `LICENSE`, `THIRD_PARTY_NOTICES.md` (including BSD-3-Clause FictionBook 2.0 `FictionBookGenres.xsd` notice), `PRIVACY.md`, `SECURITY.md`, and `docs/PROVIDER_TERMS.md` are current (zero new runtime dependencies added).
- [x] Existing `v1.0.0-beta.1`, `v1.0.0-beta.2`, and unpublished draft `v1.0.0-beta.3` tags/releases remain untouched.

## 2. Privacy, Credential Hygiene & Repository Cleanliness

- [x] Zero commercial EPUB, PDF, FB2, FBZ, CBZ, or CBT files tracked in Git.
- [x] Zero credentials, API keys, tokens, `settings.json`, `credentials.enc`, `credentials.json`, `metadata_cache.db`, or `.epub-metamanager.lock` tracked in Git.
- [x] `.epubcheck_reports/` remains strictly gitignored and excluded from all review and release archives.
- [x] Screenshots in `assets/screenshots/` use only synthetic books, neutral paths, and synthetic covers.
- [x] Public documentation contains aggregate statistics only (no private book titles, authors, filenames, ISBNs, individual file hashes, covers, or raw validation logs).
- [x] Automated release archive verification rejects `.env`, `.epub-metamanager.lock`, `.epub`, `.pdf`, `.fb2`, `.fbz`, `.fb2.gz`, `.cbz`, `.cbt` and scans packed entries for JWT / Google API key patterns.

## 3. Testing, Integrity & Compatibility

- [x] Shared single-file transaction architecture (`persistence.py`, `mutations.py`) verified across all document write paths, backup restores, Content Cleanup, renames, genre catalog saves, and credential saves.
- [x] Windows NTFS `lstat`/`fstat` `st_ctime_ns` divergence fixed and verified across all eight supported document formats (`tests/test_windows_persistence.py`), plus Windows read-only candidate temp cleanup and cross-process locking.
- [x] Complete Windows 11 x64 (`Python 3.13.17`) suite passes with `EPUBCHECK_JAR`, official `FB2_SCHEMA`/`COMIC_SCHEMA`, and built Windows EXE (`METAMANAGER_EXE`), plus independent `pikepdf`/`reportlab` QA PDF validation.
- [x] Complete Ubuntu 26.04.1 LTS WSL2 (`Python 3.14.4`) verification passes under Xvfb, High-DPI (`1024×768 @ 144 DPI`), live WSLg `--gui-smoke-test`, and local Linux PyInstaller build (`libstdc++.so.6` excluded, zero `GLIBCXX`/`CXXABI` versioned symbols, `test_28_extracted_package` passed).
- [x] Full 303-book real-world EPUB compatibility audit re-verified with W3C EPUBCheck `v5.4.0` (`302/302` passed, `604/604` round-trips, `299/299` cover replacements, `0` new regressions, `303/303` originals unchanged via SHA-256).
- [x] `pip-audit` reports `0` known vulnerabilities and `packaging/sbom.cdx.json` is regenerated.
- [ ] Local branch reviewed, merged/pushed to `origin/main` after explicit owner approval, and all GitHub Actions CI + CodeQL jobs pass on `main`.

## 4. Cross-Platform Packaging & Draft Prerelease

- [ ] Annotated tag `v1.0.0-beta.4` pushed to trigger `.github/workflows/release.yml` (after explicit owner approval).
- [ ] All four official portable archives built and smoke-tested (`Windows-x64.zip`, `Linux-x64.tar.gz` on `ubuntu-22.04` enforcing `GLIBC <= 2.35` and no bundled `libstdc++.so.6`, `macOS-arm64.zip`, `macOS-x64.zip`) with verified `SHA256SUMS.txt`, standalone `sbom.cdx.json`, and GitHub Artifact Attestations.
- [ ] VirusTotal verification completed for official `v1.0.0-beta.4` release artifacts.
- [ ] Draft prerelease reviewed and manually published on GitHub.
