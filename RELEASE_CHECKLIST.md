# Release Checklist (`v1.0.0-beta.3`)

Verification checklist for **EPUB MetaManager** `v1.0.0-beta.3` (local release candidate pending owner review).

## 1. Version, Identity & Legal

- [x] Product identity centralized in `app_info.py` (`EPUB MetaManager`, `APP_VERSION = '1.0.0-beta.3'`, `MIT License`, `Copyright (c) 2026 RadSthaal`).
- [x] SemVer comparison verifies `1.0.0-beta.3` > `1.0.0-beta.2` > `1.0.0-beta.1`.
- [x] MIT `LICENSE`, `THIRD_PARTY_NOTICES.md`, `PRIVACY.md`, `SECURITY.md`, and `docs/PROVIDER_TERMS.md` are current (zero new runtime dependencies added).
- [x] Existing `v1.0.0-beta.1` and `v1.0.0-beta.2` tags and published releases remain untouched.

## 2. Privacy, Credential Hygiene & Repository Cleanliness

- [x] Credential exposure audit completed across source tree, Git history, and all four `v1.0.0-beta.2` release archives (`0` exposed tokens/keys).
- [x] Zero commercial EPUB, PDF, FB2, FBZ, CBZ, or CBT files tracked in Git.
- [x] Zero credentials, API keys, tokens, `settings.json`, `credentials.enc`, `credentials.json`, or `metadata_cache.db` tracked in Git.
- [x] Screenshots in `assets/screenshots/` use only synthetic books, neutral paths, and synthetic covers.
- [x] Public documentation contains aggregate statistics only (no private book titles, authors, filenames, ISBNs, individual file hashes, covers, or raw validation logs).
- [x] Automated release archive verification rejects `.env`, `.epub`, `.pdf`, `.fb2`, `.fbz`, `.fb2.gz`, `.cbz`, `.cbt` and scans packed entries for JWT / Google API key patterns.

## 3. Testing, Security & Compatibility

- [x] Complete local automated regression test suite passes on Windows (`123 passed, 0 failed, 1 skipped` across 12 modules).
- [x] Full Ubuntu 26.04 WSL2 verification completed (`122 passed, 0 failed, 2 skipped` under Xvfb; WSLg cover rendering and dialog sizing verified across EPUB/PDF/FB2/FBZ/FB2.GZ/CBZ/CBT; local Linux PyInstaller build passed `--gui-smoke-test` with `cover_ok=True` under both Xvfb and WSLg).
- [x] Re-verified 303-book real-world EPUB compatibility audit with stricter `(severity, ID, resource, message)` diff (`302/302 pass`, `0` new regressions, `303/303` originals unchanged via SHA-256).
- [x] `requirements-constraints.txt` verified on Python 3.13 (Windows) and Python 3.14.4 (Ubuntu 26.04 WSL2); `pip-audit` reports `0` known vulnerabilities; `packaging/sbom.cdx.json` is up to date.
- [ ] Local changes committed and pushed to `main` after explicit owner approval; all GitHub Actions CI jobs pass on `main` prior to tagging.

## 4. Cross-Platform Packaging & Draft Prerelease

- [ ] Annotated tag `v1.0.0-beta.3` pushed to trigger `.github/workflows/release.yml` (after owner approval).
- [ ] All four portable archives built and smoke-tested (`Windows-x64.zip`, `Linux-x64.tar.gz` with `GLIBC <= 2.35` check and Xvfb `--gui-smoke-test`, `macOS-arm64.zip`, `macOS-x64.zip`) with verified `SHA256SUMS.txt` and GitHub Artifact Attestations.
- [ ] VirusTotal verification completed for official `v1.0.0-beta.3` release artifacts.
- [ ] Draft prerelease reviewed and manually published on GitHub.
