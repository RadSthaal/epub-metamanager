# Roadmap

This document outlines completed quality milestones and potential future improvements for **EPUB MetaManager**. Planned items are candidate directions under consideration, not existing functionality or guaranteed delivery commitments.

---

## Completed Milestones

- **Real-world EPUB compatibility audit (`v1.0.0-beta.2`):** Verified metadata round-trips, cover replacement, archive-entry content preservation, byte-identical backup restoration, and W3C EPUBCheck `v5.4.0` pre/post-edit validation across 302 DRM-free EPUB 2 and EPUB 3 files (0 newly introduced EPUBCheck errors or warnings).
- **Failure-injection file-safety tests:** Added automated fault-injection coverage in `tests/test_file_safety_faults.py` for interrupted writes, disk-full (`ENOSPC`), permission failures, external file modification, corrupt backups, failed backup restoration, and partial batch-operation failures.
- **Reproducible dependency constraints:** Added `requirements-constraints.txt` for CI and release workflows with monthly Dependabot updates and `pip-audit` checks.

---

## Potential Future Improvements

1. **EPUBCheck validation of synthetic fixtures in CI**
   - Evaluate running W3C EPUBCheck against synthetic EPUB 2 and EPUB 3 test outputs inside GitHub Actions CI in addition to the existing built-in structural checks.

2. **Native interactive Linux and macOS desktop verification**
   - Complete interactive desktop verification of the standalone Linux x64 (`.tar.gz`) and macOS (`arm64` and `x64`) packages across common desktop environments and display scaling configurations, and address any platform-specific issues found.

3. **Expanded PDF compatibility testing**
   - Broaden real-world PDF metadata, XMP namespace, encryption, signature, and document-preservation testing across diverse PDF producers.

4. **Future code-signing evaluation**
   - Evaluate code signing and notarization options for Windows and macOS release packages to reduce SmartScreen and Gatekeeper warnings on first launch.

5. **Additional ebook formats (after existing functionality is sufficiently verified)**
   - Evaluate adding further formats (such as FB2, CBZ, or MOBI/AZW3) once EPUB and PDF reliability and cross-platform desktop verification are well established. See [docs/FORMAT_ROADMAP.md](docs/FORMAT_ROADMAP.md).
