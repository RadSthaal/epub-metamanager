# Release Checklist (`v1.0.0-beta.2`)

Verification checklist for **EPUB MetaManager** `v1.0.0-beta.2`.

## 1. Version, Identity & Legal

- [x] Product identity centralized in `app_info.py` (`EPUB MetaManager`, `APP_VERSION = '1.0.0-beta.2'`, `MIT License`, `Copyright (c) 2026 RadSthaal`).
- [x] SemVer comparison verifies `1.0.0-beta.2` > `1.0.0-beta.1`.
- [x] MIT `LICENSE`, `THIRD_PARTY_NOTICES.md`, `PRIVACY.md`, `SECURITY.md`, and `docs/PROVIDER_TERMS.md` are current and bundled in release archives.
- [x] Existing `v1.0.0-beta.1` tag and published release remain untouched.

## 2. Privacy & Repository Hygiene

- [x] Zero commercial EPUB or PDF files tracked in Git (`git ls-files '*.epub' '*.pdf'`).
- [x] Zero credentials, API keys, tokens, `settings.json`, `credentials.enc`, `credentials.json`, or `metadata_cache.db` tracked in Git.
- [x] Screenshots in `assets/screenshots/` use only synthetic books and synthetic covers.
- [x] Public documentation contains aggregate statistics only (no private book titles, authors, filenames, ISBNs, individual file hashes, covers, or raw validation logs).

## 3. Testing, Security & Compatibility

- [x] Complete automated regression test suite passes (`pytest -v tests`).
- [x] Real-world EPUB compatibility audit completed with W3C EPUBCheck `v5.4.0` (302/302 valid EPUBs passed, 0 newly introduced errors or warnings).
- [x] `requirements-constraints.txt` used by CI and release workflows; `pip-audit` reports 0 known vulnerabilities; `packaging/sbom.cdx.json` is up to date.
- [x] All GitHub Actions CI jobs pass on `main` prior to tagging.

## 4. Cross-Platform Packaging & Draft Prerelease

- [ ] Annotated tag `v1.0.0-beta.2` pushed to trigger `.github/workflows/release.yml`.
- [ ] All four portable archives built and smoke-tested (`Windows-x64.zip`, `Linux-x64.tar.gz`, `macOS-arm64.zip`, `macOS-x64.zip`) with verified `SHA256SUMS.txt`.
- [ ] Draft prerelease reviewed and manually published on GitHub.
