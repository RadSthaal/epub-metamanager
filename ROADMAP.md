# Roadmap

This document outlines completed quality milestones and potential future improvements for **EPUB MetaManager**. Planned items are candidate directions under consideration, not existing functionality or guaranteed delivery commitments.

---

## Completed Milestones

- **Real-world EPUB compatibility audit (`v1.0.0-beta.2`):** Verified metadata round-trips, cover replacement, archive-entry content preservation, byte-identical backup restoration, and W3C EPUBCheck `v5.4.0` pre/post-edit validation across 302 DRM-free EPUB 2 and EPUB 3 files (0 newly introduced EPUBCheck errors or warnings).
- **CI EPUBCheck, Linux GLIBC Baseline & Artifact Attestations (`v1.0.0-beta.3`):** Automated W3C EPUBCheck `v5.4.0` validation of synthetic EPUB 2/3 fixtures in `.github/workflows/ci.yml`, switched Linux builds to Ubuntu 22.04 (`GLIBC <= 2.35`), fixed frozen Linux cover rendering (`PIL._tkinter_finder` + Tk 8.6 PNG fallback), added packaged `--gui-smoke-test` under Xvfb, and added SHA-pinned GitHub Artifact Attestations (`actions/attest-build-provenance`) to `.github/workflows/release.yml`.
- **Multi-format expansion & review/validation workflows (`v1.0.0-beta.3`):** Added FB2, FB2.ZIP, and CBZ (`ComicInfo.xml`) support, safe offline Visual Content Cleanup Before/After Preview, side-by-side Metadata Change Review with cover comparison, non-blocking Windows menu bar hover navigation, recently opened folders, and optional local EPUBCheck validation in the GUI.
- **Failure-injection file-safety tests:** Added automated fault-injection coverage in `tests/test_file_safety_faults.py` and `tests/test_beta3_features.py` for interrupted writes, disk-full (`ENOSPC`), permission failures, external file modification, corrupt backups, failed backup restoration, and partial batch-operation failures.
- **Reproducible dependency constraints:** Added `requirements-constraints.txt` for CI and release workflows with monthly Dependabot updates and `pip-audit` checks.

---

## Potential Future Improvements

1. **Native interactive Linux and macOS desktop verification**
   - Complete interactive desktop verification of the standalone Linux x64 (`.tar.gz`, Ubuntu 22.04 / GLIBC `<= 2.35` baseline) across multiple distributions (Debian, Ubuntu, Fedora) and macOS (`arm64` and `x64`) packages.

2. **Expanded PDF, FB2, and CBZ real-world compatibility testing**
   - Broaden real-world metadata, encoding, and preservation testing across diverse PDF producers, FictionBook generators, and ComicInfo.xml tools.

3. **Code signing (SignPath Foundation & macOS notarization)**
   - Apply for free open-source Windows Authenticode signing via SignPath Foundation and evaluate macOS code signing/notarization to reduce SmartScreen, Gatekeeper, and heuristic AV false positives.

4. **Additional legacy/proprietary ebook formats (evaluation only)**
   - Evaluate feasibility of additional formats (such as MOBI/AZW3, CBR, or M4B/MP3) only where safe, reliable open-source editing without external proprietary tooling is practical. See [docs/FORMAT_ROADMAP.md](docs/FORMAT_ROADMAP.md).
