# Roadmap

This document outlines completed quality milestones, the next planned development version, and potential future directions for **EPUB MetaManager**. Planned items are candidate directions under consideration, not existing functionality or guaranteed delivery commitments. EPUB MetaManager preserves its lightweight, offline-first, direct-file editing identity and will not introduce a mandatory library database.

---

## Completed Milestones

- **Native Document Audit, Metadata Normalization & Reliability (`v1.0.0-beta.5`, published public prerelease `2026-12-22`):** Integrated zero-dependency Native Document Audit (`0.4.1`) for EPUB 2/3, FB2/FB2.ZIP/FBZ/FB2.GZ, CBZ, and CBT alongside optional official W3C EPUBCheck; integrated Metadata Normalizer (`0.2.1`) with Conservative/Standard/Advanced/Custom profiles, read-only `GenreCatalog` snapshots, staged-only transaction-safe approval, and Collection Consistency Analysis; strengthened EPUB 2/3 creator/subject XML identity preservation and FictionBook dual category/person preservation; resolved Ubuntu 22.04 `libXft` emoji stability; completed full licensing audit (`LICENSES/` bundled, FictionBook `BSD-2-Clause`, Anansi ComicInfo `MIT`); expanded automated suite to `506` tests across `36` modules; completed large-scale multi-format (`1,291` documents: `895/895` eligible supported passed, `391/391` unsupported safely refused, `0` unexpected failures) and EPUBCheck `v5.4.0` (`302/302` eligible EPUBs passed, `0` new regressions) compatibility verification; and published cross-platform archives with per-platform CycloneDX 1.5 SBOMs and GitHub Artifact Attestations.
- **Shared single-file transaction architecture & integrity hardening (`v1.0.0-beta.4`, unpublished milestone superseded by `v1.0.0-beta.5`):** Unified all document saves, backup restorations, Content Cleanup writes, renames, genre catalog updates, and credential persistence through `persistence.py` and `mutations.py` with streaming SHA-256 snapshots, non-blocking directory locking, immutable approval plans, verified exclusive backup publication, copy-on-write EPUB cover replacement, strict FictionBook 2.0 & ComicInfo v2.0 XSD compliance, multilingual PDF XMP preservation, high-DPI dialog layout reserves, and Linux `libstdc++.so.6` exclusion + ELF ABI verification.
- **Multi-format expansion, review workflows & CI attestations (`v1.0.0-beta.3`, unpublished milestone superseded by `v1.0.0-beta.5`):** Added FB2/FB2.ZIP/FBZ/FB2.GZ/CBZ/CBT support, safe offline Visual Content Cleanup Preview, side-by-side Metadata Change Review, optional local EPUBCheck GUI, Ubuntu 22.04 (`GLIBC <= 2.35`) Linux baseline, and SHA-pinned GitHub Artifact Attestations.
- **Real-world EPUB compatibility audit (`v1.0.0-beta.2`, published `2026-12-15`):** Verified metadata round-trips, cover replacement, archive-entry content preservation, byte-identical backup restoration, and W3C EPUBCheck `v5.4.0` validation across 302 DRM-free EPUB 2/3 files with zero regressions.

---

## In Progress (`v1.0.0-dev.2` — Integrated Document Workspace, Target `v1.0.0-rc.1`)

- **Shared Document Foundation (Stage A):** Revision-pinned `ArchiveSession` (avoiding repeated full-archive SHA-256 hashing on warm page reads while preserving strong identity/change-stamp verification), read-only `document_protection.py` (distinguishing `none`, `drm`, `unknown_encryption`, `font_obfuscation`, `password_pdf`, `signed_pdf`, `encrypted_archive`, and `inconclusive`), and GUI-independent `operations.py` registry.
- **Shared Document Preview & Content Search (Stages B–C):** Offline, non-executing `document_preview.py` (`EPUB`, `CBZ`/`CBT`/`CB7`/`CBR`, `FB2`, `PDF` Book Card/notice), `DocumentPreviewDialog` with "Find Selected" integration, and `content_search.py` (exact Unicode NFC/casefold/whitespace-collapse source-span mapping).
- **EPUB Appearance Editor (Stage D):** Integrated MIT-licensed `epub_appearance` (`tinycss2==1.5.1`, `webencodings==0.6.1`, BSD-3-Clause) with `Preview Only`, `Reader Controlled`, `Adaptive Theme`, and `Forced Theme` modes, reversible host-side recovery journals, and `appearance_dialog.py`.
- **Advanced Content Editing (Stage E):** Structured XML Find & Replace (`content_editor.py`), repeated-content detection, safe paragraph/section removal, configurable editorial protection, and mandatory technical integrity checks alongside existing URL/domain cleanup.
- **Repair, Modernization & Optimization (Stage F):** Conservative diagnostic-driven EPUB repair (`epub_repair.py`), reference-safe image optimization (`image_optimizer.py`: Lossless, Reader Compatible, Modern/WebP, Custom), and semantic EPUB 2 → EPUB 3 modernization (`epub_modernizer.py`) retaining `toc.ncx`.
- **Batch Processing Profiles (Stage G):** Declarative ordered multi-step workflows (`batch_profiles.py`, `batch_profile_dialog.py`) supporting save/duplicate/import/export, dry runs, preflight collision/dirty/protection checks, combined single-candidate transactions per document, validation regression gating, and structured reports.
- **Optional `libarchive` distribution assessment:** Documented in [docs/LIBARCHIVE_DISTRIBUTION_ASSESSMENT.md](docs/LIBARCHIVE_DISTRIBUTION_ASSESSMENT.md) (`libarchive` remains optional; no third-party GPL/LGPL binaries bundled).

## Next Planned Development Version (`v1.0.0-beta.6`)

The next planned development version is **`v1.0.0-beta.6`**, focusing on **shared archive infrastructure**:

- **Shared Archive Service:** Consolidate shared resource budgets, archive path-safety rules, signature validation, and common read/write container abstractions across supported archive-backed formats without weakening the independent validation boundary between document editors and `document_audit`/`epub_audit` (see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).
- **Common security policies & reporting:** Standardize archive and XML resource-limit policies, container error classification, and diagnostic reporting across modules.
- **Foundation for future archive formats:** Prepare clean, reusable container boundaries so future archive formats (`CB7`, `CBR`, `FB2.BZ2`, `FB2.XZ`) can be evaluated and integrated cleanly without duplicating archive-safety logic, while preserving the existing EPUB ZIP implementation unless a demonstrated need justifies changing it.

---

## Potential Future Directions (Post-`beta.6`, Not Yet Implemented)

### 1. Shared Preview & Change Plans
- **Shared document preview & consistent cross-module change plans:** Align Batch Edit, Normalization, Content Cleanup, and future repair/appearance proposals under a shared reviewable plan and preview model.

### 2. Extended Archive Formats
- **Comic archive expansion:** Investigate safe reading/writing for `CB7` (7z), reading and lossless conversion for `CBR` (RAR), and lossless comic archive conversion (`CBR` → `CBZ`/`CBT`).
- **Additional FictionBook wrappers:** Evaluate `FB2.BZ2` and `FB2.XZ` support and pluggable archive backends where permissive, safe dependencies exist.

### 3. Preview and Appearance
- **Document Preview Engine:** Rich offline preview with chapter navigation, comic page preview, PDF preview, and Book Card Preview.
- **Appearance Engine (deferred reference module):** Future optional EPUB reading appearance workflow supporting **Preview Only**, **Reader Controlled**, **Adaptive Theme**, and **Forced Theme** modes, predefined/custom themes, contrast/typography/CSS analysis, E-Ink simulation, revision-aware restoration planning, and physical e-reader compatibility profiles.

### 4. Repair and Conversion
- **EPUB Repair & Optimization:** Internal reference repair, navigation (`nav`/`ncx`) editing, resource optimization, EPUB 2 to EPUB 3 conversion, and EPUB Pack/Unpack tooling built strictly on reviewable transactions.
- **Additional ebook formats & conversion (evaluation only):** Evaluate `MOBI` and `AZW3` feasibility and safe document conversion only where reliable open-source handling without proprietary tooling is practical. See [docs/FORMAT_ROADMAP.md](docs/FORMAT_ROADMAP.md).
- **Native PDF validation:** Investigate feasible native or opt-in PDF structural validation (currently deferred).

### 5. Optional Collection Functionality & Cross-Platform Distribution
- **Optional collection workflows:** Watched folders, optional ephemeral/opt-in library indexing (never mandatory), saved searches, and expanded collection-wide consistency workflows.
- **Cross-platform desktop verification & code signing:** Native bare-metal Linux (Ubuntu 22.04 / Debian / Fedora) and macOS (`arm64` / `x64`) interactive desktop verification, Windows Authenticode signing via SignPath Foundation, macOS code signing/notarization, and optional AppImage/DMG packages.
