# Roadmap

This document outlines completed quality milestones and potential future improvements for **EPUB MetaManager**. Planned items are candidate directions under consideration, not existing functionality or guaranteed delivery commitments.

---

## Completed Milestones

- **Shared single-file transaction architecture & integrity hardening (`v1.0.0-beta.4` local RC):** Unified all document saves, backup restorations, Content Cleanup writes, renames, genre catalog updates, and credential persistence through `persistence.py` and `mutations.py` with streaming SHA-256 snapshots, non-blocking directory locking, immutable approval plans, verified exclusive backup publication, copy-on-write EPUB cover replacement, strict FictionBook 2.0 & ComicInfo v2.0 official XSD compliance, multilingual PDF XMP preservation, high-DPI dialog layout reserves, and Linux `libstdc++.so.6` exclusion + ELF ABI verification (`224` automated tests across `19` modules; re-verified 302/302 real-world EPUBCheck `v5.4.0` compatibility audit with `0` regressions).
- **CI EPUBCheck, Linux GLIBC Baseline & Artifact Attestations (`v1.0.0-beta.3`):** Automated W3C EPUBCheck `v5.4.0` validation of synthetic EPUB 2/3 fixtures in `.github/workflows/ci.yml`, switched Linux builds to Ubuntu 22.04 (`GLIBC <= 2.35`), fixed frozen Linux cover rendering (`PIL._tkinter_finder` + Tk 8.6 PNG fallback), added packaged `--gui-smoke-test` under Xvfb, and added SHA-pinned GitHub Artifact Attestations (`actions/attest-build-provenance`) to `.github/workflows/release.yml`.
- **Multi-format expansion & review/validation workflows (`v1.0.0-beta.3`):** Added FB2, FB2.ZIP, FBZ, FB2.GZ, CBZ, and CBT (`ComicInfo.xml`) support, safe offline Visual Content Cleanup Before/After Preview, side-by-side Metadata Change Review with cover comparison, non-blocking Windows menu bar hover navigation, recently opened folders, and optional local EPUBCheck validation in the GUI.
- **Real-world EPUB compatibility audit (`v1.0.0-beta.2`):** Verified metadata round-trips, cover replacement, archive-entry content preservation, byte-identical backup restoration, and W3C EPUBCheck `v5.4.0` pre/post-edit validation across 302 DRM-free EPUB 2 and EPUB 3 files (0 newly introduced EPUBCheck errors or warnings).
- **Reproducible dependency constraints:** Added `requirements-constraints.txt` for CI and release workflows with monthly Dependabot updates and `pip-audit` checks.

---

## Potential Future Improvements

### 1. EPUB & Format Validation Depth
- **Expanded real-world PDF, FB2, CBZ, and CBT compatibility testing:** Broaden real-world metadata, encoding, XMP, and archive preservation testing across diverse PDF producers, FictionBook generators, and `ComicInfo.xml` tools (including optional Poppler `pdfinfo`/`pdftotext` and `pikepdf`/`libqpdf` validation in QA).
- **Deeper EPUB 2/3 & Content Cleanup analysis:** Improve handling of complex multi-author `file-as` identity matching, complex EPUB cover-page SVG/XHTML wrappers, and richer Content Cleanup CSS/overlay awareness while preserving conservative safety guarantees.
- **Extended official XSD / schema validation in CI:** Consider caching or pinning official FictionBook 2.0 and ComicInfo v2.0 XSD schemas for repeatable CI schema validation alongside EPUBCheck.

### 2. Multi-Format & Metadata Tooling
- **Additional legacy/proprietary ebook formats (evaluation only):** Evaluate feasibility of additional formats (such as MOBI/AZW3, CBR, or M4B/MP3) only where safe, reliable open-source editing without external proprietary tooling is practical. See [docs/FORMAT_ROADMAP.md](docs/FORMAT_ROADMAP.md).
- **Library hygiene, normalization, and batch workflows:** Explore declarative metadata normalization profiles (author/series consistency, language-code normalization, configurable rename templates, and extended audit/duplicate rules) built strictly on immutable reviewable proposals through `mutations.py`/`persistence.py`.
- **Large-collection responsiveness:** Profile and optimize streaming snapshot hashing and incremental UI refresh for multi-thousand-book folders without weakening byte-level external-change detection.

### 3. Cross-Platform Desktop Verification, Packaging & Signing
- **Native interactive Linux and macOS desktop verification:** Complete interactive desktop verification of the official standalone Linux x64 (`.tar.gz`, Ubuntu 22.04 / `GLIBC <= 2.35` baseline) across multiple distributions (Debian, Ubuntu, Fedora) and native macOS (`arm64` and `x64`) desktop environments, including minimum-host and high-DPI accessibility checks.
- **Code signing and notarization (SignPath Foundation & Apple Developer):** Apply for free open-source Windows Authenticode signing via SignPath Foundation and evaluate macOS code signing/notarization to reduce SmartScreen, Gatekeeper, and heuristic antivirus false positives.
- **Linux AppImage / native package formats:** Evaluate publishing verified AppImage or distro-friendly packages alongside the portable `.tar.gz` archive.

### 4. Security, Privacy & Reliability Hardening
- **Network/sync-folder filesystem resilience:** Test and document behavior on SMB, NFS, FAT/exFAT, OneDrive/Dropbox sync folders, and macOS APFS/case-insensitive volumes, refining lock and conflict messaging where appropriate.
- **Repeatable release security verification:** Maintain SLSA GitHub Artifact Attestations, CycloneDX SBOM publishing, `pip-audit` gating, and repeatable VirusTotal release artifact verification across releases.
- **Provider & concurrency edge cases:** Continue tightening in-flight provider cancellation/UI isolation and concurrent multi-instance `genres.json` conflict workflows.
