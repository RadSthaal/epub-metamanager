# Roadmap

This document outlines completed milestones, the published `v1.0.0-rc.2` release candidate, and potential future directions for **EPUB MetaManager**. Planned items are candidate directions under consideration, not existing functionality or guaranteed delivery commitments. EPUB MetaManager preserves its lightweight, offline-first, direct-file editing identity and will not introduce a mandatory library database.

---

## Completed Milestones

- **macOS TLS, Theme & Layout Fixes ([`v1.0.0-rc.2`](https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-rc.2), published public release candidate `2026-12-31`):**
  - Targeted bugfix release addressing Issues [#11](https://github.com/RadSthaal/epub-metamanager/issues/11) and [#12](https://github.com/RadSthaal/epub-metamanager/issues/12) (PRs `#14` and `#15`, commit `875f5198101ca04260ae8b735c9e9be1e4622f6e`): shared OS-native TLS via `truststore` (`0.10.5`) with controlled `certifi` (`2026.11.20`) fallback, distinct TLS/Apple `SecTrust` error classification, `--verify-https` diagnostics, redacted `app.log` startup logging, macOS `clam`-derived `epub-light`/`epub-dark` pre-construction theme bootstrap with native menu bar preservation, WCAG AA `ttk.Button` genre chips, Cover Browser and compact toolbar layout fixes, and automated cross-platform GUI & visual verification workflows.
- **Integrated Document Workspace ([`v1.0.0-rc.1`](https://github.com/RadSthaal/epub-metamanager/releases/tag/v1.0.0-rc.1), published public release candidate `2026-12-26`):**
  - **Shared Archive Service:** Consolidated resource budgets, archive path-safety rules, signature validation, and lossless CBZ/CBT conversion (`archive_service/`), plus read-only optional OS `libarchive` support for CB7/CBR and compressed FictionBook containers (`FB2.BZ2`, `FB2.XZ`) (documented in [docs/LIBARCHIVE_DISTRIBUTION_ASSESSMENT.md](docs/LIBARCHIVE_DISTRIBUTION_ASSESSMENT.md); no third-party GPL/LGPL binaries bundled).
  - **Shared Document Foundation:** Revision-pinned `ArchiveSession`, read-only `document_protection.py` (distinguishing `none`, `drm`, `unknown_encryption`, `font_obfuscation`, `password_pdf`, `signed_pdf`, `encrypted_archive`, and `inconclusive`), and GUI-independent `operations.py` registry.
  - **Shared Document Preview & Content Search:** Offline, non-executing `document_preview.py` (`EPUB`, `CBZ`/`CBT`/`CB7`/`CBR`, `FB2`, `PDF` Book Card/notice) with `nav.xhtml` → `toc.ncx` → heading chapter title fallbacks, `DocumentPreviewDialog` with collapsible Technical Details, match navigation, Preview-to-Edit handoffs (`Find & Replace Selected…`, `Propose Removal…`, `Cleanup Rule…`), and `content_search.py` (exact Unicode NFC/casefold/whitespace-collapse source-span mapping).
  - **EPUB Appearance Editor:** Integrated MIT-licensed `epub_appearance` (`tinycss2==1.5.1`, `webencodings==0.6.1`, BSD-3-Clause) with `Preview Only`, `Reader Controlled`, `Adaptive Theme`, and `Forced Theme` modes, live visual offline chapter Before/After preview, collapsible CSS/contrast details, reversible host-side recovery journals, and `appearance_dialog.py`.
  - **Advanced Content Editing:** Structured XML Find & Replace (`content_editor.py`), repeated-content detection, safe paragraph/section removal, configurable editorial protection, and mandatory technical integrity checks alongside existing URL/domain cleanup (`workspace_dialogs.py`).
  - **Repair, Modernization & Optimization:** Conservative diagnostic-driven EPUB repair (`epub_repair.py`), reference-safe image optimization (`image_optimizer.py`: Lossless, Reader Compatible, Modern/WebP, Custom with explicit lossy and resize disclosure), and semantic EPUB 2 → EPUB 3 modernization (`epub_modernizer.py`) retaining `toc.ncx` with optional official EPUBCheck validation gating (`workspace_dialogs.py`).
  - **Batch Processing Profiles & Consolidated GUI:** Declarative ordered multi-step workflows (`batch_profiles.py`, `batch_profile_dialog.py`) with ordered post-edit rename collision preflight, single-rename enforcement, authentic SHA-256-bound validation gate evidence reuse (`native_validation.py`), unified validation workflow with shared optional EPUBCheck setup (`dialogs.py`), consolidated 7-menu bar (`File`, `Edit`, `Metadata`, `Document`, `Batch`, `View`, `Help`), context-sensitive book-list actions (`gui.py`), and platform-scoped runtime icon asset allowlist (`packaging/epub_metadata_editor.spec`).
  - **Automated Release Verification Tooling (post-RC1 tag on `main`):** Three-job secret-isolated GitHub Actions workflow (`.github/workflows/virustotal-release-verify.yml`) and Windows Credential Manager support in `tools/virustotal_release_scan.py`, verified live against published `v1.0.0-rc.1` (`8/8` VirusTotal reports completed, `7/8` zero detections; see [RELEASE_SECURITY.md](RELEASE_SECURITY.md)).
- **Native Document Audit, Metadata Normalization & Reliability (`v1.0.0-beta.5`, published public prerelease `2026-12-22`):** Integrated zero-dependency Native Document Audit (`0.4.1`) for EPUB 2/3, FB2/FB2.ZIP/FBZ/FB2.GZ, CBZ, and CBT alongside optional official W3C EPUBCheck; integrated Metadata Normalizer (`0.2.1`) with Conservative/Standard/Advanced/Custom profiles, read-only `GenreCatalog` snapshots, staged-only transaction-safe approval, and Collection Consistency Analysis; strengthened EPUB 2/3 creator/subject XML identity preservation and FictionBook dual category/person preservation; resolved Ubuntu 22.04 `libXft` emoji stability; completed full licensing audit (`LICENSES/` bundled, FictionBook `BSD-2-Clause`, Anansi ComicInfo `MIT`); expanded automated suite to `506` tests across `36` modules; completed large-scale multi-format (`1,291` documents: `895/895` eligible supported passed, `391/391` unsupported safely refused, `0` unexpected failures) and EPUBCheck `v5.4.0` (`302/302` eligible EPUBs passed, `0` new regressions) compatibility verification; and published cross-platform archives with per-platform CycloneDX 1.5 SBOMs and GitHub Artifact Attestations.
- **Shared single-file transaction architecture & integrity hardening (`v1.0.0-beta.4`, unpublished milestone superseded by `v1.0.0-beta.5`):** Unified all document saves, backup restorations, Content Cleanup writes, renames, genre catalog updates, and credential persistence through `persistence.py` and `mutations.py` with streaming SHA-256 snapshots, non-blocking directory locking, immutable approval plans, verified exclusive backup publication, copy-on-write EPUB cover replacement, strict FictionBook 2.0 & ComicInfo v2.0 XSD compliance, multilingual PDF XMP preservation, high-DPI dialog layout reserves, and Linux `libstdc++.so.6` exclusion + ELF ABI verification.
- **Multi-format expansion, review workflows & CI attestations (`v1.0.0-beta.3`, unpublished milestone superseded by `v1.0.0-beta.5`):** Added FB2/FB2.ZIP/FBZ/FB2.GZ/CBZ/CBT support, safe offline Visual Content Cleanup Preview, side-by-side Metadata Change Review, optional local EPUBCheck GUI, Ubuntu 22.04 (`GLIBC <= 2.35`) Linux baseline, and SHA-pinned GitHub Artifact Attestations.
- **Real-world EPUB compatibility audit (`v1.0.0-beta.2`, published `2026-12-15`):** Verified metadata round-trips, cover replacement, archive-entry content preservation, byte-identical backup restoration, and W3C EPUBCheck `v5.4.0` validation across 302 DRM-free EPUB 2/3 files with zero regressions.

*(Historical planning note: Earlier plans for separate `v1.0.0-beta.6`–`v1.0.0-beta.10` releases were superseded by the consolidated `integration/v1.0` programme culminating in `v1.0.0-rc.1`.)*

---

## Potential Future Directions (Post-`v1.0.0-rc.2`, Not Yet Implemented)

### 0. Planned `v1.1` Technical Debt & Architecture Consolidation *(Deferred)*
- **Module & helper consolidation:** Incrementally consolidate overlapping helper code and remove confirmed obsolete scripts or unused paths identified during post-integration reviews, preserving the lightweight, offline-first modular monolith architecture.
- **Test-architecture review (real-`App` GUI integration coverage):** Evaluate where existing dialog tests rely on mocked or list-backed application stubs rather than the real `gui.App` data model (`books` dict + `book_order` + `scope_books()`), informed by the `v1.0.0-rc.2` book-selection defects tracked in [#16](https://github.com/RadSthaal/epub-metamanager/issues/16).
- **Documentation & screenshot maintenance:** Official frozen cross-platform and source-mode workspace dialog screenshots for `v1.0.0-rc.2` are now published in `README.md` (with the Batch Processing Profiles screenshot pending `v1.0.0-rc.3`). Keep user guides and screenshots aligned as future dialogs evolve.
- **Dependency advisory cleanup:** Remove the temporary scoped `CVE-2026-137940` `pip-audit` CI exception once an official patched Pillow release (targeted for `13.1.0`) is published on PyPI.

### 1. EPUB Authoring & Navigation
- **EPUB Pack / Unpack tooling:** Safe directory-based pack/unpack workflow built on reviewable transactions.
- **Interactive TOC editor:** Visual editing of EPUB navigation documents (`nav.xhtml` and `toc.ncx`).

### 2. Additional Formats & Validation
- **Full PDF preview & structural validation:** In-app PDF page preview and opt-in or native PDF structural validation (currently deferred; Book Card/notice preview is supported).
- **MOBI / AZW3 (KF8):** Evaluation only, strictly where reliable open-source handling without proprietary tooling is practical. See [docs/FORMAT_ROADMAP.md](docs/FORMAT_ROADMAP.md).
- **KEPUB export:** Optional Kobo EPUB export under evaluation.

### 3. Optional Collection Functionality & Interoperability
- **Optional collection indexing & watched folders:** Opt-in, non-mandatory library indexing, watched folders, saved searches, and expanded collection-wide consistency workflows.
- **External tool interoperability:** Optional integration points with external reader/validation workflows without introducing mandatory external dependencies.

### 4. Cross-Platform Distribution & Signing
- **Code signing & notarization:** Windows Authenticode signing (e.g. via SignPath Foundation) and macOS code signing/notarization.
- **Additional packaging formats:** AppImage and DMG distribution packages, plus native bare-metal Linux (Ubuntu 22.04 / Debian / Fedora) and macOS (`arm64` / `x64`) interactive desktop verification.
- **Optional bundled `libarchive`:** Re-evaluate optional distribution packaging only if licensing, provenance, and maintenance trade-offs warrant it (currently optional OS-provided only).
