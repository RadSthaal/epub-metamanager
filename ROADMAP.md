# Roadmap

This document outlines completed quality milestones, the next planned development version, and potential future directions for **EPUB MetaManager**. Planned items are candidate directions under consideration, not existing functionality or guaranteed delivery commitments. EPUB MetaManager preserves its lightweight, offline-first, direct-file editing identity and will not introduce a mandatory library database.

---

## Completed Milestones

- **Native Document Audit, Metadata Normalization & Reliability (`v1.0.0-beta.5`, published public prerelease `2026-12-22`):** Integrated zero-dependency Native Document Audit (`0.4.1`) for EPUB 2/3, FB2/FB2.ZIP/FBZ/FB2.GZ, CBZ, and CBT alongside optional official W3C EPUBCheck; integrated Metadata Normalizer (`0.2.1`) with Conservative/Standard/Advanced/Custom profiles, read-only `GenreCatalog` snapshots, staged-only transaction-safe approval, and Collection Consistency Analysis; strengthened EPUB 2/3 creator/subject XML identity preservation and FictionBook dual category/person preservation; resolved Ubuntu 22.04 `libXft` emoji stability; completed full licensing audit (`LICENSES/` bundled, FictionBook `BSD-2-Clause`, Anansi ComicInfo `MIT`); expanded automated suite to `506` tests across `36` modules; completed large-scale multi-format (`1,291` documents: `895/895` eligible supported passed, `391/391` unsupported safely refused, `0` unexpected failures) and EPUBCheck `v5.4.0` (`302/302` eligible EPUBs passed, `0` new regressions) compatibility verification; and published cross-platform archives with per-platform CycloneDX 1.5 SBOMs and GitHub Artifact Attestations.
- **Shared single-file transaction architecture & integrity hardening (`v1.0.0-beta.4`, unpublished milestone superseded by `v1.0.0-beta.5`):** Unified all document saves, backup restorations, Content Cleanup writes, renames, genre catalog updates, and credential persistence through `persistence.py` and `mutations.py` with streaming SHA-256 snapshots, non-blocking directory locking, immutable approval plans, verified exclusive backup publication, copy-on-write EPUB cover replacement, strict FictionBook 2.0 & ComicInfo v2.0 XSD compliance, multilingual PDF XMP preservation, high-DPI dialog layout reserves, and Linux `libstdc++.so.6` exclusion + ELF ABI verification.
- **Multi-format expansion, review workflows & CI attestations (`v1.0.0-beta.3`, unpublished milestone superseded by `v1.0.0-beta.5`):** Added FB2/FB2.ZIP/FBZ/FB2.GZ/CBZ/CBT support, safe offline Visual Content Cleanup Preview, side-by-side Metadata Change Review, optional local EPUBCheck GUI, Ubuntu 22.04 (`GLIBC <= 2.35`) Linux baseline, and SHA-pinned GitHub Artifact Attestations.
- **Real-world EPUB compatibility audit (`v1.0.0-beta.2`, published `2026-12-15`):** Verified metadata round-trips, cover replacement, archive-entry content preservation, byte-identical backup restoration, and W3C EPUBCheck `v5.4.0` validation across 302 DRM-free EPUB 2/3 files with zero regressions.

---

## In Progress (`1.0.0-dev.2` — Integrated Document Workspace, Target `v1.0.0-rc.1`)

- **Shared Document Foundation (Stage A):** Revision-pinned `ArchiveSession` (avoiding repeated full-archive SHA-256 hashing on warm page reads while preserving strong identity/change-stamp verification), read-only `document_protection.py` (distinguishing `none`, `drm`, `unknown_encryption`, `font_obfuscation`, `password_pdf`, `signed_pdf`, `encrypted_archive`, and `inconclusive`), and GUI-independent `operations.py` registry.
- **Shared Document Preview & Content Search (Stages B–C):** Offline, non-executing `document_preview.py` (`EPUB`, `CBZ`/`CBT`/`CB7`/`CBR`, `FB2`, `PDF` Book Card/notice) with `nav.xhtml` → `toc.ncx` → heading chapter title fallbacks, `DocumentPreviewDialog` with collapsible Technical Details, improved match navigation, and Preview-to-Edit handoffs (`Find & Replace Selected…`, `Propose Removal…`, `Cleanup Rule…`), and `content_search.py` (exact Unicode NFC/casefold/whitespace-collapse source-span mapping).
- **EPUB Appearance Editor (Stage D):** Integrated MIT-licensed `epub_appearance` (`tinycss2==1.5.1`, `webencodings==0.6.1`, BSD-3-Clause) with `Preview Only`, `Reader Controlled`, `Adaptive Theme`, and `Forced Theme` modes, live visual offline chapter Before/After preview, collapsible CSS/contrast details, reversible host-side recovery journals, and `appearance_dialog.py`.
- **Advanced Content Editing (Stage E):** Structured XML Find & Replace (`content_editor.py`), repeated-content detection, safe paragraph/section removal, configurable editorial protection, and mandatory technical integrity checks alongside existing URL/domain cleanup, exposed interactively via `workspace_dialogs.py` (**Document → Advanced Content Editor (EPUB)…**).
- **Repair, Modernization & Optimization (Stage F):** Conservative diagnostic-driven EPUB repair (`epub_repair.py`), reference-safe image optimization (`image_optimizer.py`: Lossless, Reader Compatible, Modern/WebP, Custom), and semantic EPUB 2 → EPUB 3 modernization (`epub_modernizer.py`) retaining `toc.ncx` with optional official EPUBCheck validation gating, exposed interactively via `workspace_dialogs.py` (**Document → EPUB Repair…**, **Document → Optimize Images & Resources (EPUB)…**, **Document → Modernize EPUB 2 to EPUB 3…**).
- **Batch Processing Profiles & Consolidated GUI (Stages G–H):** Declarative ordered multi-step workflows (`batch_profiles.py`, `batch_profile_dialog.py`) with ordered post-edit rename collision preflight, single-rename enforcement, preserved EPUBCheck validation settings, visual step picker, and Dry Run/Run summary banner; unified validation workflow with shared optional EPUBCheck setup (`dialogs.py`); and consolidated 7-menu bar (`File`, `Edit`, `Metadata`, `Document`, `Batch`, `View`, `Help`) with context-sensitive book-list actions (`gui.py`).
- **Shared Archive Service (Milestone 1, completed on `integration/v1.0`):** Consolidated resource budgets, archive path-safety rules, signature validation, and lossless CBZ/CBT conversion (`archive_service/`), plus read-only optional `libarchive` support for CB7/CBR (documented in [docs/LIBARCHIVE_DISTRIBUTION_ASSESSMENT.md](docs/LIBARCHIVE_DISTRIBUTION_ASSESSMENT.md); no third-party GPL/LGPL binaries bundled).

*(Historical planning note: Earlier plans for separate `v1.0.0-beta.6`–`v1.0.0-beta.10` releases were superseded by the consolidated `integration/v1.0` programme targeting `v1.0.0-rc.1`.)*

---

## Potential Future Directions (Post-`v1.0.0-rc.1`, Not Yet Implemented)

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
