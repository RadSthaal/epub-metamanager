# Roadmap

This document outlines completed quality milestones and potential future directions for **EPUB MetaManager**. Planned items are candidate directions under consideration, not existing functionality or guaranteed delivery commitments. EPUB MetaManager preserves its lightweight, offline-first, direct-file editing identity and will not introduce a mandatory library database.

---

## Completed Milestones

- **Native Document Audit, Metadata Normalization & Real-World Corpus Verification (`v1.0.0-beta.5` local RC):** Integrated zero-dependency Native Document Audit (`0.4.1`) for EPUB 2/3, FB2/FB2.ZIP/FBZ/FB2.GZ, CBZ, and CBT alongside optional official W3C EPUBCheck; integrated Metadata Normalizer (`0.2.1`) with Conservative/Standard/Advanced/Custom profiles, read-only `GenreCatalog` snapshots, staged-only transaction-safe approval, and Collection Consistency Analysis; completed full licensing audit (`LICENSES/` bundled, FictionBook `BSD-2-Clause`, Anansi ComicInfo `MIT`); expanded automated suite to `401` tests across `32` modules; audited `1,291` real-world corpus documents across 13 format categories (`895/895` eligible supported passed, `391/391` unsupported safely refused, `0` failures) plus the `303`-book private EPUB collection (`302/302` passed, `0` regressions).
- **Shared single-file transaction architecture & integrity hardening (`v1.0.0-beta.4` local RC):** Unified all document saves, backup restorations, Content Cleanup writes, renames, genre catalog updates, and credential persistence through `persistence.py` and `mutations.py` with streaming SHA-256 snapshots, non-blocking directory locking, immutable approval plans, verified exclusive backup publication, copy-on-write EPUB cover replacement, strict FictionBook 2.0 & ComicInfo v2.0 XSD compliance, multilingual PDF XMP preservation, high-DPI dialog layout reserves, and Linux `libstdc++.so.6` exclusion + ELF ABI verification.
- **Multi-format expansion, review workflows & CI attestations (`v1.0.0-beta.3` unpublished draft):** Added FB2/FB2.ZIP/FBZ/FB2.GZ/CBZ/CBT support, safe offline Visual Content Cleanup Preview, side-by-side Metadata Change Review, optional local EPUBCheck GUI, Ubuntu 22.04 (`GLIBC <= 2.35`) Linux baseline, and SHA-pinned GitHub Artifact Attestations.
- **Real-world EPUB compatibility audit (`v1.0.0-beta.2`):** Verified metadata round-trips, cover replacement, archive-entry content preservation, byte-identical backup restoration, and W3C EPUBCheck `v5.4.0` validation across 302 DRM-free EPUB 2/3 files with zero regressions.

---

## Potential Future Directions (Not Implemented in `v1.0.0-beta.5`)

### 1. Shared Infrastructure
- **Shared Archive Service:** Consolidate shared resource budgets, archive path-safety rules, and common resource access without weakening independent validation boundaries (see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).
- **Common security policies & validation reporting:** Unify archive/XML security policy configuration and structured reporting across modules.
- **Shared document preview & consistent cross-module change plans:** Align Batch Edit, Normalization, Content Cleanup, and future repair/appearance proposals under a shared reviewable plan and preview model.

### 2. Extended Archive Formats
- **Comic archive expansion:** Investigate safe reading/writing for `CB7` (7z), reading and lossless conversion for `CBR` (RAR), and lossless comic archive conversion (`CBR` → `CBZ`/`CBT`).
- **Additional FictionBook wrappers:** Evaluate `FB2.BZ2` and `FB2.XZ` support and pluggable archive backends where permissive, safe dependencies exist.
- Preserve the existing EPUB ZIP implementation unless a demonstrated need justifies changing it.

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
